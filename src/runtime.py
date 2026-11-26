"""Server-owned provider binding and narrow ERP release transports."""

import base64
import hmac
import os
from dataclasses import dataclass, replace
from functools import partial
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from metatables import Keyring, configure_local_client, set_keyring_source
from metatables.models.encryption import EncryptionError, keyring_for_secret

from mainsequence.client import ResourceRelease
from erp_mail_contracts import ImportResult
from src.google_calendar import CAPABILITY as CALENDAR_CAPABILITY
from src.google_calendar import GoogleCalendar
from src.capabilities import (
    CALENDAR_BINDING,
    CALENDAR_SCOPE,
    CONTACTS_BINDING,
    PEOPLE_BINDING,
    GMAIL_BINDING,
    GMAIL_SCOPE,
)
from src.contacts import GooglePeopleContacts
from src.gmail import GoogleGmail
from src.google_oauth import GoogleOAuth, OAuthConfig
from src.lifecycle import OAuthLifecycle
from src.oauth_models import KEY_SECRET
from src.oauth_store import OAuthStore, client, require_local_source
from src.pilot import Binding, ContactsPilot
from src.release_reads import GmailReleaseReads

BINDING = CONTACTS_BINDING
ADMISSION = "/api/erp/v1/integrations/{binding}/admission/"
FENCE = "/api/crm/v1/intake/grants/"
REDEEM = "/api/connector/v1/claims/redeem/"
READS = "/api/connector/v1/reads/"
GMAIL_CORRESPONDENTS = "gmail.correspondents"
GMAIL_SELECTION = "/api/crm/v1/intake/email/selection/"
PEER_HEADER = "x-erp-connector-local-token"


def setting_uuid(name: str) -> UUID:
    try:
        return UUID(os.environ[name])
    except (KeyError, ValueError):
        raise RuntimeError(f"{name} must be configured as a UUID") from None


def hosted_release_uid() -> UUID:
    release = setting_uuid("APP_NAME")
    pin = "ERP_GOOGLE_CONTACTS_CONNECTOR_RELEASE_UID"
    if os.environ.get(pin) and setting_uuid(pin) != release:
        raise RuntimeError("Google connector release does not match its hosted runtime")
    return release


def local_origin(name: str) -> str:
    origin = os.environ.get(name, "")
    try:
        parsed = urlsplit(origin)
        if (
            parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1"}
            and parsed.port
            and not (
                parsed.path
                or parsed.query
                or parsed.fragment
                or parsed.username
                or parsed.password
            )
        ):
            return origin
    except ValueError:
        pass
    raise RuntimeError(f"{name} must be an explicit loopback HTTP origin")


def verified_local_source() -> UUID:
    if os.environ.get("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID"):
        raise RuntimeError("Local and hosted Environment settings cannot be combined")
    configure_local_client()
    source = setting_uuid("ERP_USER_PREFERENCES_DATA_SOURCE_UID")
    require_local_source(source)
    return source


def configured_key() -> bytes:
    value = os.environ.get("GOOGLE_CONNECTOR_ENCRYPTION_KEY", "")
    try:
        key = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError:
        key = b""
    if len(key) != 32:
        raise RuntimeError("GOOGLE_CONNECTOR_ENCRYPTION_KEY must encode 32 bytes")
    return key


def configure_local_keyring(key: bytes):
    def keyring(name):
        if name != KEY_SECRET:
            raise RuntimeError("Unexpected connector encryption keyring")
        return Keyring(active="local", keys={"local": key}).render()

    set_keyring_source(keyring)


def local_environment(source: UUID) -> UUID:
    return UUID(os.environ.get("ERP_USER_PREFERENCES_LOCAL_SCOPE_UID", str(source)))


class ERPReleasePeers:
    def __init__(
        self,
        binding: Binding,
        http: httpx.Client,
        *,
        settings_local_origin: str | None = None,
        crm_local_origin: str | None = None,
        peer_key: str | None = None,
        settings_release_uid: UUID | None = None,
    ):
        self.binding = binding
        self.http = http
        self.settings_local_origin = settings_local_origin
        self.crm_local_origin = crm_local_origin
        self.peer_key = peer_key
        self.settings_release_uid = settings_release_uid

    def _post(self, origin, uid, route, data, *, record_errors=False):
        try:
            if self.peer_key:
                # A saved fence may refer to an earlier, already approved
                # destination. Revalidate its local origin before use.
                if not origin:
                    return None
                parsed = urlsplit(origin)
                if (
                    parsed.scheme != "http"
                    or parsed.hostname not in {"127.0.0.1", "localhost"}
                    or not parsed.port
                    or parsed.path
                    or parsed.query
                    or parsed.fragment
                    or parsed.username
                    or parsed.password
                ):
                    return None
                response = self.http.post(
                    origin + route,
                    json=data,
                    headers={PEER_HEADER: self.peer_key},
                    follow_redirects=False,
                )
            elif uid and not origin:
                response = ResourceRelease.get(uid=str(uid)).request(
                    "POST",
                    route,
                    json=data,
                    timeout=6,
                    ready_timeout=10,
                    idempotent=True,
                    allow_redirects=False,
                )
            else:
                return None
            if record_errors and response.status_code in (400, 401, 403, 404, 409, 410, 422):
                payload = response.json()
                detail = payload.get("detail") or payload.get("error", {}).get("message")
                return {"status": "rejected", "code": response.status_code,
                        "reason": detail if isinstance(detail, str) else "CRM rejected the selected record."}
            response.raise_for_status()
            document = response.json()
            return document if isinstance(document, dict) else None
        except Exception:
            # Neither policy outages nor missing acknowledgements admit activity.
            return None

    def may_use(self, binding: Binding, actor: UUID, *, operation="read") -> int:
        result = self._post(
            self.settings_local_origin,
            self.settings_release_uid,
            ADMISSION.format(binding=binding.key),
            {"actor_uid": str(actor), **({"operation": operation} if operation != "read" else {})},
        )
        if (
            result
            and result.get("binding") == binding.key
            and result.get("environment_uid") == str(binding.environment_uid)
            and result.get("installation_uid") == str(binding.installation_uid)
            and type(result.get("policy_version")) is int
            and type(result.get("binding_generation")) is int
            and result["binding_generation"] > 0
        ):
            return result["binding_generation"]
        return 0

    def add_directory_person(self, command):
        from src.provider_http import ProviderReadError

        result = self._post(self.settings_local_origin, self.settings_release_uid,
                            f"/api/erp/v1/integrations/{PEOPLE_BINDING}/directory-person/", command, record_errors=True)
        if not result:
            raise ProviderReadError("Could not confirm this person was added. Try again to check.")
        return result

    def record_import(self, key, command):
        result = self._post(self.settings_local_origin, self.settings_release_uid,
                            f"/api/erp/v1/integrations/{key}/record-import/", command, record_errors=True)
        if result is None:
            from src.provider_http import ProviderReadError
            raise ProviderReadError("CRM could not confirm this request. Reopen the selection to check its result.")
        return result

    def import_event(self, binding_key, command):
        result = self._post(self.settings_local_origin, self.settings_release_uid,
            f"/api/erp/v1/integrations/{binding_key}/mail-import/", command.model_dump(mode="json"))
        if result is None:
            from src.provider_http import ProviderReadError
            raise ProviderReadError("ERP could not confirm this email import; the same event will be reconciled")
        return ImportResult.model_validate(result)

    def fence(self, *, release_uid: UUID, local_origin: str | None, data: dict) -> bool:
        result = self._post(local_origin, release_uid, FENCE, data)
        return bool(
            result
            and result.get("state")
            == ("open" if data["action"] == "open" else "closed")
            and result.get("generation") == data["generation"]
        )


    def selection_active(self, request: dict) -> bool:
        result = self._post(
            self.crm_local_origin, self.binding.destination_release_uid,
            GMAIL_SELECTION, request,
        )
        return bool(result and result.get("selection_active") is True)


@dataclass(frozen=True)
class WorkspaceSources:
    calendar: ContactsPilot
    calendar_provider: GoogleCalendar
    correspondents: ContactsPilot
    gmail_reads: GmailReleaseReads
    mail_import: object | None = None
    directory_contacts: ContactsPilot | None = None


class MissingOAuthRegistration(RuntimeError):
    """The connector has no registered OAuth client for this installation."""


class HostedOAuthSetupRequired(RuntimeError):
    """Required hosted connector settings have yet to be provisioned."""


def services(*, local: bool, google_http=None, verify_token=None):
    source = verified_local_source() if local else None
    environment = (
        local_environment(source)
        if local
        else setting_uuid("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID")
    )
    if not local and any(not os.environ.get(name) for name in (
        "ERP_GOOGLE_CONTACTS_INSTALLATION_UID",
        "ERP_GOOGLE_CONTACTS_CRM_RELEASE_UID",
        "ERP_GOOGLE_CONTACTS_CRM_WORKLOAD_UID",
        "ERP_GOOGLE_CONTACTS_SETTINGS_RELEASE_UID",
    )):
        raise HostedOAuthSetupRequired("The hosted Google Workspace installation has not been provisioned")
    installation = setting_uuid("ERP_GOOGLE_CONTACTS_INSTALLATION_UID")
    store = OAuthStore(environment, installation, local_source=source)
    registration = store.get_client()
    if not registration:
        raise MissingOAuthRegistration(
            "The connector OAuth application is not registered in private storage"
        )
    crm_release = setting_uuid("ERP_GOOGLE_CONTACTS_CRM_RELEASE_UID")
    binding = Binding(
        key=BINDING,
        environment_uid=environment,
        installation_uid=installation,
        destination_release_uid=crm_release,
        destination_workload_uid=(
            crm_release
            if local and not os.environ.get("ERP_GOOGLE_CONTACTS_CRM_WORKLOAD_UID")
            else setting_uuid("ERP_GOOGLE_CONTACTS_CRM_WORKLOAD_UID")
        ),
        workflow="review-contact",
    )
    http = httpx.Client(timeout=8, trust_env=False)
    peers = ERPReleasePeers(
        binding,
        http,
        settings_local_origin=local_origin("ERP_GOOGLE_CONTACTS_SETTINGS_LOCAL_ORIGIN")
        if local
        else None,
        crm_local_origin=local_origin("ERP_GOOGLE_CONTACTS_CRM_LOCAL_ORIGIN")
        if local
        else None,
        peer_key=os.environ.get("ERP_GOOGLE_CONTACTS_LOCAL_TOKEN") if local else None,
        settings_release_uid=None
        if local
        else setting_uuid("ERP_GOOGLE_CONTACTS_SETTINGS_RELEASE_UID"),
    )
    if local:
        if not peers.peer_key or len(peers.peer_key) < 32:
            raise RuntimeError(
                "Connector local peer token must contain at least 32 characters"
            )

        material = configured_key()
        configure_local_keyring(material)
    else:
        try:
            keyring = keyring_for_secret(KEY_SECRET)
        except EncryptionError as exc:
            if exc.code not in {"secret_missing", "secret_unavailable"}:
                raise
            raise HostedOAuthSetupRequired("The hosted Google Workspace keyring is unavailable") from exc
        material = keyring.keys[keyring.active]
    key = hmac.digest(material, b"google-connector:contacts-claim:v1", "sha256")
    provider = google_http if google_http is not None else http
    config = OAuthConfig.from_values(
        client_id=store.private_value(client, registration, "client_id"),
        client_secret=store.private_value(client, registration, "client_secret"),
        redirect_uri=registration["redirect_uri"],
        local=local,
    )
    oauth = (
        GoogleOAuth(config, provider)
        if verify_token is None
        else GoogleOAuth(config, provider, verify=verify_token)
    )
    lifecycle = OAuthLifecycle(binding, store, oauth, peers)
    pilot = ContactsPilot(
        binding,
        GooglePeopleContacts(provider),
        find_active_grant=lifecycle.active_grant,
        may_use=peers.may_use,
        sealing_key=key,
        access_token=lifecycle.refresh,
        open_fence=lifecycle.open_fence,
    )
    calendar = GoogleCalendar(provider)
    gmail = GoogleGmail(provider)
    from src.mail_import import MailImport
    from src.mail_reader import ImportMailbox
    from src.mail_work import WorkStore

    from src.mail_subscription import OwnerModelSettings

    work = WorkStore(store)
    imports = MailImport(binding, lifecycle, ImportMailbox(gmail), None, work, "", job_settings=OwnerModelSettings(work))
    workspace = WorkspaceSources(
        directory_contacts=ContactsPilot(
            replace(binding, key=PEOPLE_BINDING, workflow="directory-person"),
            GooglePeopleContacts(provider), find_active_grant=lifecycle.active_grant,
            may_use=peers.may_use, sealing_key=key, access_token=lifecycle.refresh,
        ),
        mail_import=imports,
        calendar=ContactsPilot(
            replace(binding, key=CALENDAR_BINDING, workflow="review-calendar-interaction"),
            None, find_active_grant=lifecycle.active_grant, may_use=peers.may_use,
            sealing_key=key, capability=CALENDAR_CAPABILITY, required_scope=CALENDAR_SCOPE,
            read_page=calendar.page,
            access_token=partial(lifecycle.refresh, scope=CALENDAR_SCOPE),
            open_fence=partial(lifecycle.open_fence, binding=CALENDAR_BINDING),
        ),
        calendar_provider=calendar,
        correspondents=ContactsPilot(
            replace(binding, key=GMAIL_BINDING, workflow="review-gmail-correspondent"),
            None, find_active_grant=lifecycle.active_grant, may_use=peers.may_use,
            sealing_key=key, capability=GMAIL_CORRESPONDENTS, required_scope=GMAIL_SCOPE,
            read_page=gmail.correspondents,
            access_token=partial(lifecycle.refresh, scope=GMAIL_SCOPE),
            open_fence=partial(lifecycle.open_fence, binding=GMAIL_BINDING),
        ),
        gmail_reads=GmailReleaseReads(
            binding, lifecycle, gmail,
            release_uid=setting_uuid("ERP_GOOGLE_CONTACTS_CONNECTOR_RELEASE_UID") if local else hosted_release_uid(),
            public_key=os.environ.get("ERP_GOOGLE_CONNECTOR_REQUEST_PUBLIC_KEY", "").replace("\\n", "\n"),
            sealing_key=hmac.digest(material, b"google-connector:gmail-review:v1", "sha256"),
        ),
    )
    return pilot, lifecycle, workspace

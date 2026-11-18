"""Google server OAuth authorization-code exchange for approved Workspace scopes."""

import base64
import hashlib
import secrets
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from src.capabilities import CONTACTS_SCOPE, SUPPORTED_SCOPES

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
CALLBACK = "/integrations/google-workspace/oauth/callback/"
LOCAL_CALLBACK_ALIAS = "/extensions/google/oauth/callback/"


class OAuthUnavailable(Exception):
    """Google did not complete a token operation."""


class GrantRevoked(OAuthUnavailable):
    """Google rejected the saved grant as invalid."""


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    redirect_uri: str

    @classmethod
    def from_values(
        cls, *, client_id: str, client_secret: str, redirect_uri: str, local: bool
    ):
        client_id, secret, redirect = (
            client_id.strip(),
            client_secret.strip(),
            redirect_uri.strip(),
        )
        parsed = urlsplit(redirect)
        allowed_paths = {CALLBACK, LOCAL_CALLBACK_ALIAS} if local else {CALLBACK}
        schemes = {"http", "https"} if local else {"https"}
        if (
            not 0 < len(client_id) <= 512
            or not 0 < len(secret) <= 8192
            or not 0 < len(redirect) <= 2048
            or not parsed.hostname
            or parsed.scheme not in schemes
            or parsed.path not in allowed_paths
            or parsed.fragment
            or parsed.query
            or parsed.username
            or parsed.password
            or (local and parsed.hostname not in {"localhost", "127.0.0.1"})
        ):
            raise RuntimeError(
                "Google OAuth client and exact callback URI are required"
            )
        return cls(client_id, secret, redirect)


def encoded(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


_jwks = jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs", timeout=8)


def verify_id_token(
    token: str, client_id: str, nonce: str, *, signing_key=None
) -> dict:
    claims = jwt.decode(
        token,
        signing_key
        if signing_key is not None
        else _jwks.get_signing_key_from_jwt(token).key,
        algorithms=["RS256"],
        audience=client_id,
        issuer=["https://accounts.google.com", "accounts.google.com"],
        options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
    )
    if (
        not isinstance(claims["nonce"], str)
        or not secrets.compare_digest(claims["nonce"], nonce)
        or not isinstance(claims["sub"], str)
        or not 0 < len(claims["sub"]) <= 255
        or ("azp" in claims and claims["azp"] != client_id)
    ):
        raise ValueError("Unverified Google account")
    return claims


class GoogleOAuth:
    def __init__(self, config: OAuthConfig, http: httpx.Client, verify=verify_id_token):
        self.config = config
        self.http = http
        self.verify = verify

    def url(self, state: str, verifier: str, nonce: str, scopes: tuple[str, ...]) -> str:
        query = urlencode(
            {
                "client_id": self.config.client_id,
                "redirect_uri": self.config.redirect_uri,
                "response_type": "code",
                "scope": " ".join(("openid", "email", *scopes)),
                "state": state,
                "nonce": nonce,
                "code_challenge_method": "S256",
                "code_challenge": encoded(
                    hashlib.sha256(verifier.encode("ascii")).digest()
                ),
                "access_type": "offline",
                "prompt": "consent",
            }
        )
        return f"{AUTHORIZE}?{query}"

    def _token(self, **data):
        try:
            response = self.http.post(
                TOKEN,
                data={
                    "client_id": self.config.client_id,
                    "client_secret": self.config.client_secret,
                    **data,
                },
            )
            if response.status_code == 400:
                error = response.json()
                if isinstance(error, dict) and error.get("error") == "invalid_grant":
                    raise GrantRevoked("The Google grant is no longer usable")
            response.raise_for_status()
            document = response.json()
            if (
                not isinstance(document, dict)
                or str(document.get("token_type", "")).casefold() != "bearer"
            ):
                raise ValueError("Unexpected token response")
            return document
        except (httpx.HTTPError, ValueError):
            raise OAuthUnavailable(
                "Google authorization is temporarily unavailable"
            ) from None

    def exchange(
        self, code: str, verifier: str, nonce: str, required: frozenset[str]
    ) -> dict:
        result = self._token(
            code=code,
            redirect_uri=self.config.redirect_uri,
            code_verifier=verifier,
            grant_type="authorization_code",
        )
        try:
            refresh = result["refresh_token"]
            scopes = frozenset(str(result.get("scope", "")).split()) & SUPPORTED_SCOPES
            if (
                not isinstance(refresh, str)
                or not refresh
                or len(refresh) > 8192
                or not required <= scopes
            ):
                raise ValueError("Missing required Google offline consent")
            claims = self.verify(result["id_token"], self.config.client_id, nonce)
            return {
                "subject": claims["sub"],
                "display_email": (
                    str(claims.get("email") or "Google account")[:320]
                    if claims.get("email_verified") is True
                    else "Google account"
                ),
                "refresh_token": refresh,
                "scopes": sorted(scopes),
            }
        except (KeyError, jwt.PyJWTError, ValueError, TypeError):
            raise OAuthUnavailable(
                "Google did not grant the required offline access"
            ) from None

    def refresh(
        self, refresh_token: str, required: frozenset[str] = frozenset({CONTACTS_SCOPE})
    ) -> str:
        result = self._token(refresh_token=refresh_token, grant_type="refresh_token")
        token = result.get("access_token")
        if not isinstance(token, str) or not token:
            raise OAuthUnavailable("Google did not return an access token")
        if "scope" in result and not required <= frozenset(str(result["scope"]).split()):
            raise GrantRevoked("A required Google permission was withdrawn")
        return token

    def revoke(self, refresh_token: str) -> bool:
        try:
            return self.http.post(REVOKE, data={"token": refresh_token}).is_success
        except httpx.HTTPError:
            return False

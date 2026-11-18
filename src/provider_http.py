"""Bounded JSON response reads from fixed Google API hosts."""

import json

import httpx

MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class ProviderReadError(Exception):
    """A bounded provider read could not complete."""


def google_json(http: httpx.Client, url: str, access: str, params: dict) -> dict:
    try:
        with http.stream(
            "GET",
            url,
            headers={"Authorization": f"Bearer {access}"},
            params=params,
            follow_redirects=False,
            timeout=10,
        ) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ProviderReadError("Google returned too much data for this review")
                body.extend(chunk)
        document = json.loads(body)
        if not isinstance(document, dict):
            raise ValueError
        return document
    except (httpx.HTTPError, ValueError, RecursionError):
        raise ProviderReadError("Google source could not be read") from None


def page_token(document: dict) -> str | None:
    token = document.get("nextPageToken")
    return token if isinstance(token, str) and 0 < len(token) <= 1024 else None

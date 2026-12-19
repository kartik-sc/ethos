import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
# Identity only. Calendar access is a later, separate consent.
SCOPES = "openid email"


class GoogleSignInError(Exception):
    """The sign-in could not be completed; `code` is safe to show on the login page."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PendingLogin:
    """Per-attempt secrets, kept in a short-lived HttpOnly cookie between redirect and callback."""

    state: str
    nonce: str
    verifier: str

    @classmethod
    def new(cls) -> "PendingLogin":
        return cls(secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48))

    def dump(self) -> str:
        raw = json.dumps({"s": self.state, "n": self.nonce, "v": self.verifier})
        return base64.urlsafe_b64encode(raw.encode()).decode()

    @classmethod
    def load(cls, value: str | None) -> "PendingLogin | None":
        try:
            data = json.loads(base64.urlsafe_b64decode((value or "").encode()))
            return cls(state=data["s"], nonce=data["n"], verifier=data["v"])
        except (ValueError, KeyError, TypeError):
            return None


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    email_verified: bool


def authorization_url(client_id: str, redirect_uri: str, pending: PendingLogin) -> str:
    challenge = hashlib.sha256(pending.verifier.encode()).digest()
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": pending.state,
        "nonce": pending.nonce,
        "code_challenge": base64.urlsafe_b64encode(challenge).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTHORIZATION_URL}?{urlencode(query)}"


def read_identity(id_token: str, client_id: str, nonce: str, now: datetime) -> GoogleIdentity:
    """Checks the claims of an ID token received straight from Google's token endpoint.

    The token arrived over TLS in reply to our own authenticated request, so OpenID Connect Core
    §3.1.3.7 lets us skip verifying its signature; every claim that binds it to this login
    attempt is still checked.
    """
    try:
        payload = id_token.split(".")[1]
        claims: dict[str, Any] = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
        if claims["iss"] not in ISSUERS or claims["aud"] != client_id:
            raise GoogleSignInError("invalid_token")
        if float(claims["exp"]) <= now.timestamp():
            raise GoogleSignInError("invalid_token")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise GoogleSignInError("invalid_token")
        return GoogleIdentity(
            sub=str(claims["sub"]),
            email=str(claims.get("email", "")).lower(),
            email_verified=claims.get("email_verified") is True,
        )
    except (IndexError, KeyError, ValueError, TypeError):
        raise GoogleSignInError("invalid_token") from None


class GoogleClient:
    """Turns an authorisation code into the signed-in identity: the only code that calls Google."""

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri

    def exchange_code(self, code: str, pending: PendingLogin, now: datetime) -> GoogleIdentity:
        try:
            response = httpx.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "redirect_uri": self._redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": pending.verifier,
                },
                timeout=10,
            )
        except httpx.HTTPError:
            raise GoogleSignInError("google_unreachable") from None
        if response.status_code != 200:
            raise GoogleSignInError("code_rejected")
        id_token = response.json().get("id_token")
        if not isinstance(id_token, str):
            raise GoogleSignInError("invalid_token")
        return read_identity(id_token, self._client_id, pending.nonce, now)

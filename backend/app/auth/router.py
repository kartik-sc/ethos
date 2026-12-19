import logging
import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import service
from app.auth.deps import OwnerSession, check_origin
from app.auth.google import GoogleClient, GoogleSignInError, PendingLogin, authorization_url
from app.auth.schemas import SessionRead
from app.core.config import Settings, get_settings
from app.core.db import get_session

logger = logging.getLogger("ethos.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

PENDING_COOKIE = "ethos_oauth"
PENDING_MAX_AGE = 600
DEV_EMAIL = "dev@localhost"


def get_google_client(settings: SettingsDep) -> GoogleClient | None:
    if None in (settings.google_client_id, settings.google_client_secret, settings.owner_email):
        return None
    assert settings.google_client_id and settings.google_client_secret
    return GoogleClient(
        settings.google_client_id,
        settings.google_client_secret.get_secret_value(),
        settings.google_redirect_uri,
    )


GoogleDep = Annotated[GoogleClient | None, Depends(get_google_client)]


def _login_error(code: str, settings: Settings) -> RedirectResponse:
    response = RedirectResponse(f"/login?error={code}", status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        PENDING_COOKIE, path="/api/v1/auth/google", secure=settings.cookies_secure, httponly=True
    )
    return response


def _set_session_cookie(response: Response, raw: str, settings: Settings) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        raw,
        max_age=settings.session_max_days * 86400,
        path="/",
        secure=settings.cookies_secure,
        httponly=True,
        samesite="lax",
    )


def _clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        secure=settings.cookies_secure,
        httponly=True,
        samesite="lax",
    )


@router.get("/session")
def read_session(
    request: Request, response: Response, session: SessionDep, settings: SettingsDep
) -> SessionRead:
    """Who is signed in, plus the CSRF token for this session. Safe to call while signed out."""
    response.headers["Cache-Control"] = "no-store"
    row = service.authenticate(
        session, request.cookies.get(settings.session_cookie_name), datetime.now(UTC), settings
    )
    return SessionRead(
        authenticated=row is not None,
        email=row.email if row else None,
        csrf_token=row.csrf_token if row else None,
        google_enabled=settings.google_enabled,
        dev_login_enabled=settings.auth_dev_login,
    )


@router.get("/google/login")
def google_login(settings: SettingsDep, google: GoogleDep) -> RedirectResponse:
    if google is None or settings.google_client_id is None:
        return _login_error("google_not_configured", settings)
    pending = PendingLogin.new()
    response = RedirectResponse(
        authorization_url(settings.google_client_id, settings.google_redirect_uri, pending),
        status.HTTP_303_SEE_OTHER,
    )
    # Lax so the browser still sends it when Google redirects back; scoped to the OAuth paths.
    response.set_cookie(
        PENDING_COOKIE,
        pending.dump(),
        max_age=PENDING_MAX_AGE,
        path="/api/v1/auth/google",
        secure=settings.cookies_secure,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/google/callback")
def google_callback(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    google: GoogleDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    pending = PendingLogin.load(request.cookies.get(PENDING_COOKIE))
    if google is None or settings.owner_email is None:
        return _login_error("google_not_configured", settings)
    if error is not None:
        return _login_error("google_denied", settings)
    if (
        pending is None
        or code is None
        or state is None
        or not secrets.compare_digest(state.encode(), pending.state.encode())
    ):
        return _login_error("invalid_state", settings)

    now = datetime.now(UTC)
    try:
        identity = google.exchange_code(code, pending, now)
        service.check_owner(session, identity, settings.owner_email)
    except GoogleSignInError as failure:
        logger.warning("sign-in failed", extra={"reason": failure.code})
        return _login_error(failure.code, settings)
    except service.NotOwnerError:
        session.rollback()
        logger.warning("sign-in rejected", extra={"reason": "not_authorised"})
        return _login_error("not_authorised", settings)

    _, raw = service.open_session(session, service.GOOGLE, identity.email, now, settings)
    logger.info("signed in", extra={"provider": service.GOOGLE})
    response = RedirectResponse("/", status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        PENDING_COOKIE, path="/api/v1/auth/google", secure=settings.cookies_secure, httponly=True
    )
    _set_session_cookie(response, raw, settings)
    return response


@router.post("/dev-login", responses={404: {"description": "Dev login is not enabled"}})
def dev_login(
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    origin: Annotated[str | None, Header()] = None,
) -> SessionRead:
    """Local development only (see AUTH_DEV_LOGIN); the setting is refused in production."""
    if not settings.auth_dev_login:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    check_origin(origin, settings)
    row, raw = service.open_session(session, service.DEV, DEV_EMAIL, datetime.now(UTC), settings)
    _set_session_cookie(response, raw, settings)
    response.headers["Cache-Control"] = "no-store"
    return SessionRead(
        authenticated=True,
        email=row.email,
        csrf_token=row.csrf_token,
        google_enabled=settings.google_enabled,
        dev_login_enabled=True,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    owner_session: OwnerSession, session: SessionDep, settings: SettingsDep, response: Response
) -> None:
    service.revoke(session, owner_session, datetime.now(UTC))
    _clear_session_cookie(response, settings)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(
    owner_session: OwnerSession, session: SessionDep, settings: SettingsDep, response: Response
) -> None:
    """Ends every session, including this one: for a lost phone or a shared computer."""
    service.revoke_all(session, datetime.now(UTC))
    _clear_session_cookie(response, settings)

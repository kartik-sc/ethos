import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth import service
from app.auth.models import AuthSession
from app.core.config import Settings, get_settings
from app.core.db import get_session

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
NOT_SIGNED_IN = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
CSRF_FAILED = HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")


def check_origin(origin: str | None, settings: Settings) -> None:
    """Browsers state the origin of every cross-site write. Clients that send none (curl, a
    server) are still held to the CSRF token."""
    if origin is not None and origin not in settings.allowed_origins:
        raise CSRF_FAILED


def current_session(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthSession:
    row = service.authenticate(
        session, request.cookies.get(settings.session_cookie_name), datetime.now(UTC), settings
    )
    if row is None:
        raise NOT_SIGNED_IN
    return row


def require_owner(
    request: Request,
    owner_session: Annotated[AuthSession, Depends(current_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    origin: Annotated[str | None, Header()] = None,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AuthSession:
    """Gate for every owner route: a live session, and for writes a matching CSRF token."""
    if request.method not in SAFE_METHODS:
        check_origin(origin, settings)
        if not csrf_token or not secrets.compare_digest(
            csrf_token.encode(), owner_session.csrf_token.encode()
        ):
            raise CSRF_FAILED
    return owner_session


OwnerSession = Annotated[AuthSession, Depends(require_owner)]

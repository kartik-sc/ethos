import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.auth.google import GoogleIdentity
from app.auth.models import AuthSession, Owner
from app.core.config import Settings

GOOGLE = "google"
DEV = "dev"
# last_seen_at is only rewritten this often, so an ordinary page load is not a database write.
TOUCH_INTERVAL = timedelta(minutes=5)


class NotOwnerError(Exception):
    """The Google account is not the allowlisted owner."""


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def check_owner(session: Session, identity: GoogleIdentity, owner_email: str) -> None:
    """Admits only the verified, allowlisted email; the first admission pins the Google `sub`."""
    if not identity.email_verified or identity.email != owner_email:
        raise NotOwnerError
    owner = session.scalars(select(Owner)).first()
    if owner is None:
        session.add(Owner(google_sub=identity.sub, email=identity.email))
        session.flush()
    elif owner.google_sub != identity.sub:
        raise NotOwnerError


def open_session(
    session: Session, provider: str, email: str, now: datetime, settings: Settings
) -> tuple[AuthSession, str]:
    """Starts a session. Returns the row and the cookie secret, which is not recoverable later."""
    session.execute(delete(AuthSession).where(AuthSession.expires_at < now))
    raw = secrets.token_urlsafe(32)
    row = AuthSession(
        token_hash=_hash(raw),
        csrf_token=secrets.token_urlsafe(32),
        provider=provider,
        email=email,
        last_seen_at=now,
        expires_at=now + timedelta(days=settings.session_max_days),
    )
    session.add(row)
    session.commit()
    return row, raw


def is_live(row: AuthSession, now: datetime, settings: Settings) -> bool:
    if row.revoked_at is not None or row.expires_at <= now:
        return False
    if row.last_seen_at + timedelta(days=settings.session_idle_days) <= now:
        return False
    # Sessions follow the current configuration: re-pointing OWNER_EMAIL or turning the dev
    # shortcut off ends the sessions it had admitted.
    if row.provider == DEV:
        return settings.auth_dev_login
    return row.provider == GOOGLE and row.email == settings.owner_email


def authenticate(
    session: Session, raw: str | None, now: datetime, settings: Settings
) -> AuthSession | None:
    if not raw:
        return None
    row = session.scalars(select(AuthSession).where(AuthSession.token_hash == _hash(raw))).first()
    if row is None or not is_live(row, now, settings):
        return None
    if now - row.last_seen_at >= TOUCH_INTERVAL:
        row.last_seen_at = now
        session.commit()
    return row


def revoke(session: Session, row: AuthSession, now: datetime) -> None:
    if row.revoked_at is None:
        row.revoked_at = now
        session.commit()


def revoke_all(session: Session, now: datetime) -> None:
    session.execute(
        update(AuthSession).where(AuthSession.revoked_at.is_(None)).values(revoked_at=now)
    )
    session.commit()

from pydantic import BaseModel


class SessionRead(BaseModel):
    """What the browser needs to know before and after signing in. Never a 401."""

    authenticated: bool
    email: str | None = None
    csrf_token: str | None = None
    google_enabled: bool
    dev_login_enabled: bool

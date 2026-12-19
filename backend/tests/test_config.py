import pytest
from pydantic import ValidationError

from app.core.config import Settings

VALID_URL = "postgresql+psycopg://ethos:pw@localhost:5432/ethos"


def test_rejects_unknown_timezone() -> None:
    with pytest.raises(ValidationError, match="unknown IANA timezone"):
        Settings(database_url=VALID_URL, default_timezone="Mars/Olympus")


def test_rejects_non_psycopg_url_without_echoing_the_secret() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(database_url="postgres://ethos:hunter2@localhost/ethos")
    assert "hunter2" not in str(exc_info.value)


def test_database_url_is_masked_in_repr() -> None:
    settings = Settings(database_url=VALID_URL)
    assert "pw@" not in repr(settings)
    assert settings.default_timezone == "Asia/Kolkata"


def sign_in_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"database_url": VALID_URL, **overrides}
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


PRODUCTION = {
    "environment": "production",
    "public_base_url": "https://ethos.example.com",
    "google_client_id": "id.apps.googleusercontent.com",
    "google_client_secret": "shh-secret",
    "owner_email": "Owner@Example.com",
}


def test_production_accepts_a_complete_sign_in_configuration() -> None:
    settings = sign_in_settings(**PRODUCTION)
    assert settings.google_enabled
    assert settings.owner_email == "owner@example.com"
    assert settings.session_cookie_name == "__Host-ethos_session"
    assert settings.google_redirect_uri == "https://ethos.example.com/api/v1/auth/google/callback"
    assert settings.allowed_origins == {"https://ethos.example.com"}


@pytest.mark.parametrize("missing", ["google_client_id", "google_client_secret", "owner_email"])
def test_production_refuses_to_start_without_sign_in(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "OWNER_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValidationError, match=missing.upper()):
        sign_in_settings(**{**PRODUCTION, missing: ""})


def test_production_requires_https() -> None:
    with pytest.raises(ValidationError, match="https"):
        sign_in_settings(**{**PRODUCTION, "public_base_url": "http://ethos.example.com"})


@pytest.mark.parametrize("environment", ["test", "production"])
def test_dev_login_is_refused_outside_development(environment: str) -> None:
    with pytest.raises(ValidationError, match="AUTH_DEV_LOGIN"):
        sign_in_settings(**{**PRODUCTION, "environment": environment, "auth_dev_login": True})


def test_dev_login_is_allowed_in_development() -> None:
    assert sign_in_settings(environment="development", auth_dev_login=True).auth_dev_login


def test_development_allows_the_local_origins_used_by_compose_and_next_dev() -> None:
    origins = sign_in_settings(environment="development").allowed_origins
    assert {"http://localhost:8080", "http://127.0.0.1:3000"} <= origins


def test_extra_origins_are_normalised() -> None:
    settings = sign_in_settings(extra_allowed_origins="https://a.example/, https://b.example")
    assert {"https://a.example", "https://b.example"} <= settings.allowed_origins


def test_idle_timeout_cannot_exceed_the_absolute_lifetime() -> None:
    with pytest.raises(ValidationError, match="SESSION_IDLE_DAYS"):
        sign_in_settings(session_idle_days=40, session_max_days=30)


def test_public_base_url_must_be_a_bare_origin() -> None:
    with pytest.raises(ValidationError, match="bare http"):
        sign_in_settings(public_base_url="https://ethos.example.com/app")
    assert sign_in_settings(public_base_url="https://ethos.example.com/").public_base_url == (
        "https://ethos.example.com"
    )


def test_google_secret_is_masked_everywhere_it_could_be_logged() -> None:
    settings = sign_in_settings(**PRODUCTION)
    assert "shh-secret" not in repr(settings)
    assert "shh-secret" not in str(settings.model_dump())
    with pytest.raises(ValidationError) as failure:
        sign_in_settings(**{**PRODUCTION, "public_base_url": "ftp://shh-secret"})
    assert "shh-secret" not in str(failure.value).replace("ftp://shh-secret", "")

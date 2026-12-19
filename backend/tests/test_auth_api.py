import base64
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import google, service
from app.auth.google import GoogleIdentity, GoogleSignInError, PendingLogin
from app.auth.models import AuthSession, Owner
from app.auth.router import get_google_client
from app.core.config import Settings, get_settings
from tests.conftest import OWNER_EMAIL, TEST_DATABASE_URL

SESSION = "/api/v1/auth/session"
PUBLIC_ROUTES = {
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/health/live"),
    ("GET", "/api/v1/auth/session"),
    ("GET", "/api/v1/auth/google/login"),
    ("GET", "/api/v1/auth/google/callback"),
    ("POST", "/api/v1/auth/dev-login"),
}
CLIENT_ID = "ethos-test.apps.googleusercontent.com"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": TEST_DATABASE_URL,
        "environment": "test",
        "google_client_id": CLIENT_ID,
        "google_client_secret": "client-secret-value",
        "owner_email": OWNER_EMAIL,
    }
    return Settings(_env_file=None, **{**values, **overrides})  # type: ignore[arg-type]


def use_settings(client: TestClient, settings: Settings) -> None:
    client.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def reset_overrides(anonymous_client: TestClient) -> Iterator[None]:
    yield
    anonymous_client.app.dependency_overrides.clear()  # type: ignore[attr-defined]


class FakeGoogle:
    def __init__(self, identity: GoogleIdentity | None = None, error: str | None = None) -> None:
        self.identity = identity
        self.error = error
        self.calls: list[tuple[str, PendingLogin]] = []

    def exchange_code(self, code: str, pending: PendingLogin, now: datetime) -> GoogleIdentity:
        self.calls.append((code, pending))
        if self.error:
            raise GoogleSignInError(self.error)
        assert self.identity is not None
        return self.identity


def sign_in_with(client: TestClient, fake: FakeGoogle) -> httpx.Response:
    """Runs the login redirect and the callback, as the browser would."""
    client.app.dependency_overrides[get_google_client] = lambda: fake  # type: ignore[attr-defined]
    started = client.get("/api/v1/auth/google/login", follow_redirects=False)
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    callback: httpx.Response = client.get(
        "/api/v1/auth/google/callback",
        params={"code": "auth-code", "state": state},
        follow_redirects=False,
    )
    return callback


def owner_identity(**overrides: object) -> GoogleIdentity:
    values: dict[str, object] = {
        "sub": "google-sub-1",
        "email": OWNER_EMAIL,
        "email_verified": True,
    }
    return GoogleIdentity(**{**values, **overrides})  # type: ignore[arg-type]


# --- Fail-closed route coverage -------------------------------------------------------------


def test_every_operation_rejects_anonymous_callers_unless_explicitly_public(
    anonymous_client: TestClient,
) -> None:
    """Walks the OpenAPI schema, so a route added later is covered with no list to update."""
    operations = {
        (method.upper(), re.sub(r"\{[^}]+\}", str(UUID(int=1)), path))
        for path, item in anonymous_client.app.openapi()["paths"].items()  # type: ignore[attr-defined]
        for method in item
    }
    assert operations >= PUBLIC_ROUTES, "PUBLIC_ROUTES lists a route that no longer exists"
    assert len(operations) > 80

    open_routes = {
        (method, path)
        for method, path in sorted(operations - PUBLIC_ROUTES)
        if anonymous_client.request(method, path, json={}).status_code != 401
    }
    assert open_routes == set()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/tasks"),
        ("POST", "/api/v1/tasks"),
        ("GET", "/api/v1/notes/folders"),
        ("GET", "/api/v1/integration-tokens"),
        ("POST", "/api/v1/integration-tokens"),
        ("GET", "/api/v1/search?q=a"),
        ("GET", "/api/v1/dashboard"),
        ("POST", "/api/v1/auth/logout"),
    ],
)
def test_anonymous_requests_are_rejected(
    anonymous_client: TestClient, method: str, path: str
) -> None:
    response = anonymous_client.request(method, path, json={})
    assert response.status_code == 401
    assert response.json() == {"detail": "Not signed in"}


def test_liveness_and_health_stay_public(anonymous_client: TestClient) -> None:
    assert anonymous_client.get("/api/v1/health/live").status_code == 200
    assert anonymous_client.get("/api/v1/health").status_code in (200, 503)


# --- Session and CSRF -----------------------------------------------------------------------


def test_session_endpoint_reports_signed_out_without_a_token(anonymous_client: TestClient) -> None:
    response = anonymous_client.get(SESSION)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "authenticated": False,
        "email": None,
        "csrf_token": None,
        "google_enabled": False,
        "dev_login_enabled": False,
    }


def test_session_endpoint_gives_the_signed_in_owner_a_csrf_token(client: TestClient) -> None:
    body = client.get(SESSION).json()
    assert body["authenticated"] is True
    assert body["email"] == OWNER_EMAIL
    assert body["csrf_token"] == client.headers["X-CSRF-Token"]


def test_writes_need_the_csrf_token(client: TestClient) -> None:
    del client.headers["X-CSRF-Token"]
    assert client.get("/api/v1/tasks").status_code == 200

    missing = client.post("/api/v1/tasks", json={"title": "Pay rent"})
    client.headers["X-CSRF-Token"] = "not-the-token"
    wrong = client.post("/api/v1/tasks", json={"title": "Pay rent"})

    assert missing.status_code == wrong.status_code == 403
    assert missing.json() == {"detail": "CSRF check failed"}


def test_a_non_ascii_csrf_header_is_a_403_not_a_crash(client: TestClient) -> None:
    response = client.post(
        "/api/v1/tasks",
        json={"title": "x"},
        headers={"X-CSRF-Token": "tökén".encode()},
    )
    assert response.status_code == 403


def test_writes_from_a_foreign_origin_are_refused_even_with_the_token(client: TestClient) -> None:
    foreign = client.post(
        "/api/v1/tasks", json={"title": "Pay rent"}, headers={"Origin": "https://evil.example"}
    )
    own = client.post(
        "/api/v1/tasks", json={"title": "Pay rent"}, headers={"Origin": "http://localhost:8080"}
    )
    assert foreign.status_code == 403
    assert own.status_code == 201


def test_a_session_from_another_login_cannot_reuse_this_csrf_token(
    client: TestClient, session: Session
) -> None:
    other, _ = service.open_session(
        session, service.GOOGLE, OWNER_EMAIL, datetime.now(UTC), get_settings()
    )
    client.headers["X-CSRF-Token"] = other.csrf_token
    assert client.post("/api/v1/tasks", json={"title": "x"}).status_code == 403


# --- Session lifetime -----------------------------------------------------------------------


def _only_session(session: Session) -> AuthSession:
    session.expire_all()
    return session.scalars(select(AuthSession)).one()


@pytest.mark.parametrize(
    "age",
    [
        {"last_seen_at": timedelta(days=15)},
        {"expires_at": timedelta(seconds=-1)},
    ],
    ids=["idle too long", "past absolute expiry"],
)
def test_expired_sessions_are_rejected(
    client: TestClient, session: Session, age: dict[str, timedelta]
) -> None:
    row = _only_session(session)
    now = datetime.now(UTC)
    if "last_seen_at" in age:
        row.last_seen_at = now - age["last_seen_at"]
    if "expires_at" in age:
        row.expires_at = now + age["expires_at"]
    session.commit()

    assert client.get("/api/v1/tasks").status_code == 401


def test_activity_slides_the_idle_window_without_writing_on_every_request(
    client: TestClient, session: Session
) -> None:
    row = _only_session(session)
    recent = datetime.now(UTC) - timedelta(minutes=1)
    row.last_seen_at = recent
    session.commit()
    client.get("/api/v1/tasks")
    assert _only_session(session).last_seen_at == recent

    row.last_seen_at = datetime.now(UTC) - timedelta(days=3)
    session.commit()
    client.get("/api/v1/tasks")
    assert datetime.now(UTC) - _only_session(session).last_seen_at < timedelta(minutes=1)


def test_changing_owner_email_ends_existing_sessions(client: TestClient) -> None:
    assert client.get("/api/v1/tasks").status_code == 200
    use_settings(client, make_settings(owner_email="someone-else@example.com"))
    assert client.get("/api/v1/tasks").status_code == 401


def test_session_cookie_is_ignored_when_it_is_not_a_known_secret(
    anonymous_client: TestClient,
) -> None:
    anonymous_client.cookies.set("ethos_session", "forged")
    assert anonymous_client.get("/api/v1/tasks").status_code == 401


def test_session_tokens_are_stored_hashed(client: TestClient, session: Session) -> None:
    raw = client.cookies["ethos_session"]
    row = _only_session(session)
    assert raw not in (row.token_hash, row.csrf_token)
    assert len(row.token_hash) == 64


# --- Logout ---------------------------------------------------------------------------------


def test_logout_revokes_the_session_server_side(client: TestClient, session: Session) -> None:
    stolen_cookie = client.cookies["ethos_session"]
    response = client.post("/api/v1/auth/logout")
    assert response.status_code == 204
    assert "ethos_session=" in response.headers["set-cookie"]
    assert _only_session(session).revoked_at is not None

    client.cookies.set("ethos_session", stolen_cookie)
    assert client.get("/api/v1/tasks").status_code == 401


def test_logout_needs_the_csrf_token(client: TestClient) -> None:
    del client.headers["X-CSRF-Token"]
    assert client.post("/api/v1/auth/logout").status_code == 403
    assert client.get("/api/v1/tasks").status_code == 200


def test_logout_all_ends_every_session(
    client: TestClient, anonymous_client: TestClient, session: Session
) -> None:
    _, other_raw = service.open_session(
        session, service.GOOGLE, OWNER_EMAIL, datetime.now(UTC), get_settings()
    )
    assert client.post("/api/v1/auth/logout-all").status_code == 204

    client.cookies.set("ethos_session", other_raw)
    assert client.get("/api/v1/tasks").status_code == 401
    assert all(row.revoked_at for row in session.scalars(select(AuthSession)))


# --- Google sign-in -------------------------------------------------------------------------


def test_login_redirects_to_google_with_pkce_state_and_nonce(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings())
    response = anonymous_client.get("/api/v1/auth/google/login", follow_redirects=False)

    target = urlsplit(response.headers["location"])
    query = {key: values[0] for key, values in parse_qs(target.query).items()}
    assert f"{target.scheme}://{target.netloc}{target.path}" == google.AUTHORIZATION_URL
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == "http://localhost:8080/api/v1/auth/google/callback"
    assert query["scope"] == "openid email"
    assert query["code_challenge_method"] == "S256"
    assert {"state", "nonce", "code_challenge"} <= query.keys()
    assert "client_secret" not in target.query
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/api/v1/auth/google" in cookie


def test_login_without_google_credentials_reports_not_configured(
    anonymous_client: TestClient,
) -> None:
    response = anonymous_client.get("/api/v1/auth/google/login", follow_redirects=False)
    assert response.headers["location"] == "/login?error=google_not_configured"


def test_owner_signs_in_and_the_session_cookie_is_locked_down(
    anonymous_client: TestClient, session: Session
) -> None:
    use_settings(anonymous_client, make_settings())
    fake = FakeGoogle(owner_identity())

    response = sign_in_with(anonymous_client, fake)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    session_cookie = next(
        value
        for value in response.headers.get_list("set-cookie")
        if value.startswith("ethos_session=")
    ).lower()
    assert "httponly" in session_cookie
    assert "samesite=lax" in session_cookie
    assert "path=/" in session_cookie
    assert anonymous_client.get("/api/v1/tasks").status_code == 200
    assert session.scalars(select(Owner)).one().google_sub == "google-sub-1"
    code, pending = fake.calls[0]
    assert code == "auth-code"
    assert pending.verifier


def test_secure_cookie_uses_the_host_prefix_over_https(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings(public_base_url="https://ethos.example.com"))
    app = anonymous_client.app
    with TestClient(app, base_url="https://ethos.example.com") as https_client:
        response = sign_in_with(https_client, FakeGoogle(owner_identity()))

    session_cookie = next(
        value
        for value in response.headers.get_list("set-cookie")
        if value.startswith("__Host-ethos_session=")
    )
    assert "Secure" in session_cookie
    assert "Domain" not in session_cookie


def test_a_google_account_that_is_not_the_owner_is_turned_away(
    anonymous_client: TestClient, session: Session
) -> None:
    use_settings(anonymous_client, make_settings())
    stranger = owner_identity(sub="stranger-sub", email="stranger@example.com")

    response = sign_in_with(anonymous_client, FakeGoogle(stranger))

    assert response.headers["location"] == "/login?error=not_authorised"
    assert "ethos_session=" not in response.headers.get("set-cookie", "")
    assert session.scalars(select(AuthSession)).all() == []
    assert session.scalars(select(Owner)).all() == []
    assert anonymous_client.get("/api/v1/tasks").status_code == 401


def test_the_owner_email_must_be_verified_by_google(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings())
    response = sign_in_with(anonymous_client, FakeGoogle(owner_identity(email_verified=False)))
    assert response.headers["location"] == "/login?error=not_authorised"


def test_the_pinned_google_account_cannot_be_swapped_by_a_matching_email(
    anonymous_client: TestClient, session: Session
) -> None:
    use_settings(anonymous_client, make_settings())
    assert sign_in_with(anonymous_client, FakeGoogle(owner_identity())).headers["location"] == "/"

    impostor = owner_identity(sub="someone-who-inherited-the-address")
    response = sign_in_with(anonymous_client, FakeGoogle(impostor))

    assert response.headers["location"] == "/login?error=not_authorised"
    assert session.scalars(select(Owner)).one().google_sub == "google-sub-1"


def test_email_comparison_ignores_case(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings(owner_email="Owner@Example.com"))
    response = sign_in_with(anonymous_client, FakeGoogle(owner_identity()))
    assert response.headers["location"] == "/"


def test_callback_rejects_a_state_that_does_not_match_the_cookie(
    anonymous_client: TestClient,
) -> None:
    use_settings(anonymous_client, make_settings())
    fake = FakeGoogle(owner_identity())
    anonymous_client.app.dependency_overrides[get_google_client] = lambda: fake  # type: ignore[attr-defined]
    anonymous_client.get("/api/v1/auth/google/login", follow_redirects=False)

    forged = anonymous_client.get(
        "/api/v1/auth/google/callback",
        params={"code": "auth-code", "state": "attacker-chosen"},
        follow_redirects=False,
    )

    assert forged.headers["location"] == "/login?error=invalid_state"
    assert fake.calls == []


def test_callback_without_a_started_login_is_rejected(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings())
    fake = FakeGoogle(owner_identity())
    anonymous_client.app.dependency_overrides[get_google_client] = lambda: fake  # type: ignore[attr-defined]

    response = anonymous_client.get(
        "/api/v1/auth/google/callback",
        params={"code": "auth-code", "state": "whatever"},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login?error=invalid_state"
    assert fake.calls == []


def test_a_login_attempt_can_only_be_completed_once(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings())
    fake = FakeGoogle(owner_identity())
    anonymous_client.app.dependency_overrides[get_google_client] = lambda: fake  # type: ignore[attr-defined]
    started = anonymous_client.get("/api/v1/auth/google/login", follow_redirects=False)
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    params = {"code": "auth-code", "state": state}

    first = anonymous_client.get(
        "/api/v1/auth/google/callback", params=params, follow_redirects=False
    )
    replay = anonymous_client.get(
        "/api/v1/auth/google/callback", params=params, follow_redirects=False
    )

    assert first.headers["location"] == "/"
    assert replay.headers["location"] == "/login?error=invalid_state"


def test_owner_declining_consent_returns_to_login(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings())
    anonymous_client.app.dependency_overrides[get_google_client] = lambda: FakeGoogle()  # type: ignore[attr-defined]
    response = anonymous_client.get(
        "/api/v1/auth/google/callback", params={"error": "access_denied"}, follow_redirects=False
    )
    assert response.headers["location"] == "/login?error=google_denied"


def test_a_google_failure_is_reported_and_creates_no_session(
    anonymous_client: TestClient, session: Session
) -> None:
    use_settings(anonymous_client, make_settings())
    response = sign_in_with(anonymous_client, FakeGoogle(error="google_unreachable"))
    assert response.headers["location"] == "/login?error=google_unreachable"
    assert session.scalars(select(AuthSession)).all() == []


# --- Google token exchange (adapter) --------------------------------------------------------


def id_token(**claims: object) -> str:
    payload = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-sub-1",
        "email": "Owner@Example.com",
        "email_verified": True,
        "nonce": "n-1",
        "exp": (datetime.now(UTC) + timedelta(minutes=5)).timestamp(),
        **claims,
    }
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"header.{body}.signature"


def read(token: str) -> GoogleIdentity:
    return google.read_identity(token, CLIENT_ID, "n-1", datetime.now(UTC))


def test_read_identity_accepts_a_well_formed_token_and_lowercases_the_email() -> None:
    assert read(id_token()) == GoogleIdentity("google-sub-1", "owner@example.com", True)


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-app.apps.googleusercontent.com"},
        {"iss": "https://evil.example"},
        {"nonce": "replayed"},
        {"exp": (datetime.now(UTC) - timedelta(seconds=1)).timestamp()},
    ],
    ids=["audience", "issuer", "nonce", "expired"],
)
def test_read_identity_rejects_tokens_not_issued_for_this_attempt(
    claims: dict[str, object],
) -> None:
    with pytest.raises(GoogleSignInError) as failure:
        read(id_token(**claims))
    assert failure.value.code == "invalid_token"


def test_read_identity_rejects_garbage() -> None:
    for garbage in ("", "one-part", "a.!!!.c", "a.e30.c"):
        with pytest.raises(GoogleSignInError):
            read(garbage)


def test_a_string_email_verified_claim_is_not_trusted() -> None:
    assert read(id_token(email_verified="true")).email_verified is False


def test_exchange_code_sends_the_pkce_verifier_and_secret_over_the_back_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, object] = {}

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        sent.update(url=url, **kwargs)
        return httpx.Response(200, json={"id_token": id_token(), "access_token": "never-stored"})

    monkeypatch.setattr(httpx, "post", fake_post)
    pending = PendingLogin("s-1", "n-1", "verifier-1")
    client = google.GoogleClient(CLIENT_ID, "client-secret-value", "http://x/callback")

    identity = client.exchange_code("the-code", pending, datetime.now(UTC))

    assert identity.email == "owner@example.com"
    assert sent["url"] == google.TOKEN_URL
    form = sent["data"]
    assert isinstance(form, dict)
    assert form["code_verifier"] == "verifier-1"
    assert form["grant_type"] == "authorization_code"
    assert form["client_secret"] == "client-secret-value"


def test_exchange_code_maps_google_rejections_and_outages(monkeypatch: pytest.MonkeyPatch) -> None:
    client = google.GoogleClient(CLIENT_ID, "s", "http://x/callback")
    pending = PendingLogin("s-1", "n-1", "v")

    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(400, json={}))
    with pytest.raises(GoogleSignInError) as rejected:
        client.exchange_code("c", pending, datetime.now(UTC))
    assert rejected.value.code == "code_rejected"

    def down(*args: object, **kwargs: object) -> httpx.Response:
        raise httpx.ConnectError("boom")

    monkeypatch.setattr(httpx, "post", down)
    with pytest.raises(GoogleSignInError) as unreachable:
        client.exchange_code("c", pending, datetime.now(UTC))
    assert unreachable.value.code == "google_unreachable"


def test_pending_login_survives_a_cookie_round_trip_and_rejects_tampering() -> None:
    pending = PendingLogin.new()
    assert PendingLogin.load(pending.dump()) == pending
    for broken in (None, "", "%%%", base64.urlsafe_b64encode(b"[]").decode()):
        assert PendingLogin.load(broken) is None


# --- Dev login ------------------------------------------------------------------------------


def test_dev_login_is_not_found_unless_enabled(anonymous_client: TestClient) -> None:
    assert anonymous_client.post("/api/v1/auth/dev-login").status_code == 404


def test_dev_login_opens_a_session_in_development_only(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings(environment="development", auth_dev_login=True))

    response = anonymous_client.post("/api/v1/auth/dev-login")

    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert anonymous_client.get("/api/v1/tasks").status_code == 200

    use_settings(anonymous_client, make_settings(environment="development", auth_dev_login=False))
    assert anonymous_client.get("/api/v1/tasks").status_code == 401


def test_dev_login_refuses_a_foreign_origin(anonymous_client: TestClient) -> None:
    use_settings(anonymous_client, make_settings(environment="development", auth_dev_login=True))
    response = anonymous_client.post(
        "/api/v1/auth/dev-login", headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403


# --- Capture tokens stay separate from the browser session ----------------------------------


def _token(client: TestClient) -> str:
    return str(client.post("/api/v1/integration-tokens", json={"name": "Phone"}).json()["token"])


def test_capture_token_works_without_a_session_or_csrf_token(
    client: TestClient, anonymous_client: TestClient
) -> None:
    token = _token(client)
    client.cookies.clear()
    client.headers.pop("X-CSRF-Token")

    response = client.post(
        "/api/v1/capture", json={"text": "Buy milk"}, headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 201


def test_the_browser_session_alone_cannot_capture(client: TestClient) -> None:
    assert client.post("/api/v1/capture", json={"text": "Buy milk"}).status_code == 401


def test_a_capture_token_cannot_reach_owner_routes(client: TestClient) -> None:
    token = _token(client)
    client.cookies.clear()
    bearer = {"Authorization": f"Bearer {token}"}

    assert client.get("/api/v1/tasks", headers=bearer).status_code == 401
    assert client.get("/api/v1/integration-tokens", headers=bearer).status_code == 401
    assert (
        client.post("/api/v1/integration-tokens", json={"name": "x"}, headers=bearer).status_code
        == 401
    )


def test_a_capture_token_is_not_a_session_cookie(client: TestClient) -> None:
    token = _token(client)
    client.cookies.set("ethos_session", token)
    assert client.get("/api/v1/tasks").status_code == 401


def test_a_revoked_token_stops_capturing(client: TestClient) -> None:
    created = client.post("/api/v1/integration-tokens", json={"name": "Phone"}).json()
    client.delete(f"/api/v1/integration-tokens/{created['id']}")
    client.cookies.clear()

    response = client.post(
        "/api/v1/capture",
        json={"text": "Buy milk"},
        headers={"Authorization": f"Bearer {created['token']}"},
    )

    assert response.status_code == 401

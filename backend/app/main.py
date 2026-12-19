from fastapi import APIRouter, Depends, FastAPI

from app.analytics.router import router as analytics_router
from app.auth.deps import require_owner
from app.auth.router import router as auth_router
from app.calendar.router import router as calendar_router
from app.commands.router import router as commands_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.dashboard.router import router as dashboard_router
from app.files.router import router as files_router
from app.goals.router import router as goals_router
from app.habits.router import router as habits_router
from app.inbox.router import router as inbox_router
from app.integrations.router import capture_router, tokens_router
from app.notes.router import router as notes_router
from app.preferences.router import router as preferences_router
from app.projects.router import router as projects_router
from app.quotes.router import router as quotes_router
from app.search.router import router as search_router
from app.system.router import router as system_router
from app.tasks.router import router as tasks_router


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging("api", settings.log_level)

    docs_enabled = settings.environment != "production"
    app = FastAPI(
        title="Ethos API",
        version="0.1.0",
        docs_url="/api/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs_enabled else None,
    )

    # Fail closed: a router added to `owner` is protected without anyone remembering to say so.
    owner = APIRouter(dependencies=[Depends(require_owner)])
    for router in (
        tasks_router,
        projects_router,
        goals_router,
        habits_router,
        inbox_router,
        preferences_router,
        quotes_router,
        dashboard_router,
        search_router,
        notes_router,
        commands_router,
        analytics_router,
        files_router,
        tokens_router,
        calendar_router,
    ):
        owner.include_router(router)

    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(auth_router)
    v1.include_router(system_router)
    # Capture clients authenticate with their own bearer token, never the browser session.
    v1.include_router(capture_router)
    v1.include_router(owner)
    app.include_router(v1)
    return app


app = create_app()

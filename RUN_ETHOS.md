# Run Ethos on Windows

Ethos runs as a Docker Compose stack:

- PostgreSQL
- Database migration
- FastAPI API
- Background worker
- Next.js frontend
- Caddy reverse proxy

## Prerequisites

- Windows 10 or 11
- Docker Desktop with the Linux containers engine
- PowerShell 5.1 or newer

No Node.js, Python, pnpm, or uv installation is required for the Docker workflow.

## Quick start

Open PowerShell in the repository root and run:

```powershell
.\run-ethos.ps1
```

The script:

1. Starts Docker Desktop if it is not already running.
2. Waits for the Docker engine.
3. Creates `.env` from `.env.example` if `.env` is missing.
4. Builds images and starts the complete stack.
5. Waits until services are healthy.
6. Opens Ethos in the default browser.

The default local application URL is:

- `http://localhost:8080`

The API health endpoint is:

- `http://localhost:8080/api/v1/health`

OpenAPI documentation is available in development at:

- `http://localhost:8080/api/docs`

## Script commands

```powershell
.\run-ethos.ps1 start       # Start or update the full stack
.\run-ethos.ps1 stop        # Stop containers without deleting data
.\run-ethos.ps1 restart     # Restart the full stack
.\run-ethos.ps1 status      # Show container status
.\run-ethos.ps1 logs        # Follow service logs
.\run-ethos.ps1 start -NoOpen # Start without opening a browser
```

## Configuration

Review `.env` before the first run. The local defaults are suitable for development. To
change the local HTTP port, update `HTTP_PORT` in `.env`; for example:

```dotenv
HTTP_PORT=8080
```

Keep `BIND_ADDRESS=127.0.0.1` for a loopback-only local server. The database is also published
only in the development Compose override on `127.0.0.1:5433`.

Change `POSTGRES_PASSWORD` for a shared or persistent environment. `.env.example` uses a
development placeholder and must not be used as a production credential.

## Manual Docker commands

```powershell
docker compose up -d --build --wait
docker compose ps
docker compose logs -f
docker compose down
```

Use `docker compose down --rmi local -v` only if you intentionally want to remove local images
and persistent database/file volumes.

## Troubleshooting

If PowerShell blocks script execution:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\run-ethos.ps1
```

If port `8080` is occupied, change `HTTP_PORT` in `.env` and rerun the script. Docker Desktop
must be running before Compose can start.

To inspect a failing service:

```powershell
docker compose ps
docker compose logs api
docker compose logs web
docker compose logs db
docker compose logs worker
docker compose logs migrate
```

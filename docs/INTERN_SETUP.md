# Options Desk Local Setup Guide

Follow this guide to run Options Desk on your Windows machine, edit the code in VS Code, and inspect both local PostgreSQL databases. Start in View only mode. Connect an approved Kite account when you need live quotes or simulated Paper fills.

## 1 Install the development tools

Install Git and VS Code, then install Docker Desktop with the WSL 2 Linux container backend. If WSL is missing, run `wsl --install` in an elevated PowerShell and restart when Windows prompts you. Start Docker Desktop before using the VS Code terminal.

- [Git for Windows](https://gitforwindows.org/)
- [VS Code on Windows](https://code.visualstudio.com/docs/setup/windows)
- [Docker Desktop on Windows](https://docs.docker.com/desktop/setup/install/windows-install/)
- [Microsoft WSL commands](https://learn.microsoft.com/en-us/windows/wsl/basic-commands)

From PowerShell, confirm that Git and Docker are ready. `docker version` should show both client and server information.

```powershell
git --version
docker version
docker compose version
```

## 2 Clone and open the repository

Ask the project owner for GitHub repository access if needed. Use the account they authorized when Git prompts for sign-in. Start from the folder where you keep your projects.

```powershell
git clone https://github.com/saurabhv28-dev/options-strategy.git
Set-Location options-strategy
code .
```

If `code` is unavailable, open VS Code and choose **File → Open Folder**. Open **Terminal → New Terminal** with the PowerShell profile. The rest of the Docker commands run from the repository root, where `docker-compose.yml` lives.

## 3 Create local configuration and start Docker

Copy the supplied example files on the first run. The `backend/env` filename has no leading dot. Compose mounts that file inside the API and recorder containers.

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path backend/env)) {
    Copy-Item backend/.env.example backend/env
}
docker compose up -d --build --wait
docker compose ps
```

The API applies its Alembic migrations and imports the validated history in `reports/backfill_5y`. The recorder prepares the tick archive tables separately. First startup can take several minutes while Docker downloads images and imports history.

| Service | Local address or container access |
| --- | --- |
| Web app | `http://localhost:5173/login` |
| API documentation | `http://127.0.0.1:8000/docs` |
| Kite login callback | `http://127.0.0.1:8765/kite/callback` |
| Recorder status | `http://127.0.0.1:8766/api/v1/recorder/status` |
| Application database | PostgreSQL at `127.0.0.1:5433` |
| Tick archive database | `archive-db` inside Compose |

Open the web app and choose **Look around without Kite** to inspect the desk without a broker session. The application starts in Paper mode. Live quotes and Paper fills need a working Kite connection.

## 4 Connect Kite for market data

Use your own approved Kite Connect app credentials. In the Kite developer console, register `http://127.0.0.1:8765/kite/callback` exactly. In `backend/env`, set `KITE_ENABLED=true`, enter your `KITE_API_KEY` and `KITE_API_SECRET`, and keep `KITE_LIVE_ORDERS_ENABLED=false` for internship development. Keep the key, secret, and session tokens in local configuration and out of Git.

```powershell
docker compose restart api recorder
```

At `http://localhost:5173/login`, choose **Login with Kite**, complete Zerodha sign-in, and then choose **Enter desk · Paper** when the checks pass. Sign in again after a trading API restart or when the daily Kite session expires. The recorder receives the daily session through a private Docker volume and can continue through a desk restart. During a supported trading session, check **Tick recorder** in Cockpit for its feed state, pending ticks, and last database update. A fresh install has no previously recorded live ticks.

## 5 Connect to PostgreSQL

The `db` service stores the application, Paper positions, settings, and imported benchmarks. The independent `archive-db` service stores recorded ticks, instrument details, and minute bars. Compose maintains a separate persistent volume for each database.

```powershell
docker compose exec db psql -U options -d intelligence
```

In `psql`, run `\dt` to list tables and `SELECT version_num FROM alembic_version;` to check the schema revision. Type `\q` to exit. In pgAdmin or DBeaver, connect to host `127.0.0.1`, port `5433`, database `intelligence`, and user `options`. Use `POSTGRES_PASSWORD` from your local `.env`.

```powershell
docker compose exec archive-db psql -U options -d ticks
```

Use `\dt feed_*` to confirm `feed_ticks`, `feed_instruments`, and `feed_bars`. To check today's capture, run this read-only query in the archive database. A zero count is expected before the first live batch.

```sql
SELECT count(*) AS packets,
       max(received_at) AT TIME ZONE 'Asia/Kolkata' AS latest_ist
FROM feed_ticks
WHERE session_date = (now() AT TIME ZONE 'Asia/Kolkata')::date;
```

The recorder commits tick batches about every two minutes. A fresh status timestamp with a pending queue can mean ticks are still on disk awaiting their batch. `feed_instruments` identifies each contract. `feed_bars` contains one-minute summaries. `FEED_ARCHIVE_FROM` in Compose routes reads on or after the archive cutover date to `ticks` and older sessions to `intelligence`.

Confirm the basic setup by opening Cockpit and the API docs, then connecting to both databases. The API status should report Paper mode on a fresh checkout.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/system/status
```

For additional broker and recorder details, see `docs/KITE_SETUP.md`.

## 6 Edit and run checks in VS Code

| Path | Where to start |
| --- | --- |
| `frontend/src/` | React pages, shared API types, styling |
| `backend/main.py` | FastAPI app and route registration |
| `backend/execution_service.py` | Position lifecycle and order execution |
| `backend/recorder_app.py` | Independent tick recorder and schedule |
| `backend/migrations/versions/` | Application database migrations |
| `backend/tests/` | Backend regression tests |

For frontend hot reload, install Node.js 22, matching the Docker image. Leave the API running in Docker and stop its UI container to free port 5173.

```powershell
docker compose stop ui
Set-Location frontend
npm.cmd ci
npm.cmd run dev -- --host 127.0.0.1 --strictPort
```

Open `http://localhost:5173`. Vite proxies `/api` and `/ws` to port 8000. After editing, run `npm.cmd run build` from `frontend` to check TypeScript and the production bundle. To return to the Docker UI, stop Vite with Ctrl+C, go to the repository root, and run `docker compose up -d --build --no-deps ui`.

For backend tests, install Python 3.12 and use a local virtual environment. In VS Code select `.venv\Scripts\python.exe` with **Python: Select Interpreter**.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.venv\Scripts\python.exe -m pytest -q backend/tests/test_strategy.py
```

After changing backend code, rebuild the API with `docker compose up -d --build --no-deps api`. Rebuild the `recorder` service separately when its source changes. Use a feature branch for your own work.

## 7 Stop and troubleshoot

Run `docker compose stop` when you finish. The local database and recorder volumes persist so you can resume later. A volume removal with `docker compose down -v` erases this checkout's stored data.

| Symptom | Check |
| --- | --- |
| Docker cannot connect | Start Docker Desktop and run `docker version`. |
| Port already in use | Stop the other local instance. Docker UI and Vite share port 5173. |
| API stays unhealthy | Run `docker compose logs --tail 80 api db` and check the startup import and `backend/env` file. |
| Kite callback fails | Confirm the exact 8765 redirect and start sign-in from `localhost:5173`. |
| Tick archive is empty | Check the recorder status, daily Kite sign-in, market hours, and last database commit. |

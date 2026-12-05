# AirGuard backend

FastAPI service for the AirGuard frontend. It stores accounts, personal exposure preferences, incoming sensor readings, and alerts in Neon Postgres when `DATABASE_URL` is configured. SQLite remains available as a local fallback.

## Run locally

Requires Python 3.10 or later.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:AIRGUARD_SECRET_KEY = "use-a-long-random-secret-here"
$env:AIRGUARD_CORS_ORIGINS = "http://localhost:5173"
uvicorn app.main:app --reload
```

The API automatically loads Neon CLI variables from `.env.local`. It uses the pooled `DATABASE_URL` for requests. If that variable is absent, the database defaults to `./airguard.db`; set `AIRGUARD_DATABASE` to change the SQLite file location. The API listens on `http://127.0.0.1:8000`. Interactive API documentation is at `/docs`; `GET /health` is a public health check.

Set a unique, long `AIRGUARD_SECRET_KEY` before running outside local development. Configure `AIRGUARD_CORS_ORIGINS` with the exact frontend origins you use.

The repository is linked to the Neon project `fancy-bread-04246326` and its production branch. Neon CLI keeps database credentials in the ignored `.env.local` file; never commit that file. `DATABASE_URL_UNPOOLED` is also available there for one-off direct database tasks. The Neon CLI configuration is in `neon.ts`.

## API

All routes below use the `/api/v1` prefix. Authenticated routes expect `Authorization: Bearer <accessToken>`.

| Method | Route | Purpose |
| --- | --- | --- |
| POST | `/auth/signup` | Create an account; body: `{ "name", "email", "password" }` |
| POST | `/auth/login` | Sign in; body: `{ "email", "password" }` |
| GET | `/me` | Get user, personal profile, and device/alert preferences |
| PUT | `/me/profile` | Save `{ "age", "outdoorHours" }` |
| PUT | `/me/preferences` | Save `{ "sensitivity", "haptic", "deviceConnected" }` |
| POST | `/readings` | Ingest PM2.5, optional heart rate/dose/timestamp/source |
| GET | `/readings/latest` | Most recent sensor reading |
| GET | `/readings` | History; optional ISO `start`, `end`, `limit`, `offset` |
| GET | `/dashboard` | Latest reading, 24-hour aggregate, dose limit, alert count |
| GET | `/alerts` | Alert history with `limit` and `offset` |

Successful signup/login returns `{ "accessToken", "tokenType", "expiresIn", "user" }`. Duplicate email returns `409`; invalid credentials or bearer token return `401`. Validation failures return FastAPI's `422` response.

## Frontend integration

The checked-in frontend currently has no API client: its authentication callback only updates React state, its current sensor readings are generated in the browser, and its history and alert lists are hard-coded. Point its API base URL at this service and wire signup/login plus the authenticated routes above to replace those values. A physical sensor or companion device should post readings to `POST /api/v1/readings` using a user access token.

The API persists data but does not supply live air-quality data or connect to Bluetooth hardware. Alert thresholds follow the frontend's sensitivity values (12, 35.4, and 55.4 µg/m³). A reading above the configured threshold creates an alert.

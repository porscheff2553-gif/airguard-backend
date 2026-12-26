# AirGuard backend

The API behind the AirGuard frontend. It handles accounts, stores wristband readings, works out inhaled dose and raises alerts.

- **Code:** FastAPI (Python 3.10 or later)
- **Database:** [Neon](https://neon.com) Postgres
- **Hosting:** [Render](https://render.com), configured in `render.yaml`

The frontend is in the `airguard-frontend` repository. [Connecting the frontend](#connecting-the-frontend) explains how the two fit together.

## Endpoints at a glance

| Method | Path | Used for |
| --- | --- | --- |
| GET | [`/health`](#get-health) | Render health check |
| POST | [`/api/v1/auth/signup`](#post-apiv1authsignup) | Create Account form |
| POST | [`/api/v1/auth/login`](#post-apiv1authlogin) | Sign In form |
| GET | [`/api/v1/me`](#get-apiv1me) | Load the user's profile, settings and device |
| PATCH | [`/api/v1/me/profile`](#patch-apiv1meprofile) | Device screen: age and outdoor hours |
| PATCH | [`/api/v1/me/settings`](#patch-apiv1mesettings) | Alert sensitivity, alert type, units, wristband toggle |
| POST | [`/api/v1/readings`](#post-apiv1readings) | Send a wristband reading |
| GET | [`/api/v1/dashboard`](#get-apiv1dashboard) | Home screen and the Alerts badge |
| GET | [`/api/v1/history/24h`](#get-apiv1history24h) | History screen, 24H tab |
| GET | [`/api/v1/history/7d`](#get-apiv1history7d) | History screen, 7D tab |
| GET | [`/api/v1/alerts`](#get-apiv1alerts) | Alerts screen log |

The Health screen is fixed text, so it needs no endpoint. A running server also has interactive docs at `/docs`.

## Conventions

**Authentication.** Everything except `/health`, signup and login needs the token returned by signup or login:

```
Authorization: Bearer <accessToken>
```

**Timezone.** `/readings`, `/dashboard`, `/history/*` and `/alerts` accept `?tz=`, an IANA timezone name such as `America/Los_Angeles`. It decides when "today" starts and how times are displayed. The default is `UTC`. In the browser, use `Intl.DateTimeFormat().resolvedOptions().timeZone`.

**Missing data.** Hours and days without readings have `null` values, not `0`.

**Units.** PM2.5 is in µg/m³, dose in µg and dose rate in µg/min. The API always returns µg/m³. The app saves the `units` choice (`imperial` is labelled "AQI") but doesn't convert the displayed values yet.

**Errors.** Errors have a `detail` field. It is a string, except for body or query validation errors (`422`), where it is usually a list of objects with a `msg`.

| Status | Meaning |
| --- | --- |
| 401 | Wrong email or password, or a missing, invalid or expired token |
| 409 | The email is already registered |
| 422 | A field or query parameter is missing or invalid |

## Endpoint reference

### GET /health

Returns `{ "status": "ok", "service": "airguard-api", "time": "..." }`. It does not check the database, so frequent health checks don't stop Neon from suspending when idle.

### POST /api/v1/auth/signup

Creates an account. Returns `201`.

```json
{ "name": "Jordan Lee", "email": "you@example.com", "password": "secret1" }
```

Passwords must be 6 to 128 characters. Emails are not case-sensitive.

```json
{
  "accessToken": "eyJzdWIi...",
  "tokenType": "bearer",
  "expiresIn": 604800,
  "user": { "id": "a5FeH...", "name": "Jordan Lee", "email": "you@example.com" }
}
```

`expiresIn` is in seconds.

### POST /api/v1/auth/login

Takes `{ "email", "password" }`. Returns `200` with the same response as signup.

### GET /api/v1/me

Returns everything needed to restore the app's state after sign-in.

```json
{
  "user": { "id": "a5FeH...", "name": "Jordan Lee", "email": "you@example.com" },
  "profile": { "age": 34, "outdoorHours": 4, "maxDailyDose": 42 },
  "settings": {
    "sensitivity": "standard",
    "threshold": 35.4,
    "haptic": "vibration",
    "units": "metric",
    "btConnected": false
  },
  "device": { "name": "AirBand Pro", "btConnected": false, "battery": 81, "lastSyncAt": "2026-12-26T01:30:52Z" }
}
```

The values under `profile` and `settings` are the defaults for a new account. `battery` and `lastSyncAt` come from readings and are `null` until one supplies them.

### PATCH /api/v1/me/profile

Updates one or both fields. Omitted fields don't change.

```json
{ "age": 34, "outdoorHours": 4 }
```

`age` is a whole number from 1 to 120, and `outdoorHours` is from 0 to 24. Numeric strings such as `"34"` also work, because the frontend stores these fields as strings. Returns the `profile` object shown above, with the new `maxDailyDose`.

### PATCH /api/v1/me/settings

Updates any of these fields. Omitted fields don't change.

| Field | Values |
| --- | --- |
| `sensitivity` | `conservative` (12 µg/m³), `standard` (35.4), `relaxed` (55.4) |
| `haptic` | `vibration`, `led`, `both` |
| `units` | `metric`, `imperial` |
| `btConnected` | `true`, `false` |

Returns the `settings` object shown above plus `alertCount`, because changing the sensitivity changes the Alerts badge.

### POST /api/v1/readings

Stores one reading. Returns `201`. Send one about every 5 minutes, and at least every 10 for a complete dose total.

```json
{
  "pm25": 62.1,
  "heartRate": 120,
  "battery": 81,
  "location": "Mission District, SF",
  "recordedAt": "2026-12-26T01:28:35Z"
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `pm25` | Yes | 0 to 2000 |
| `heartRate` | No | 1 to 300, whole number. If missing, the user is assumed to be resting |
| `battery` | No | 0 to 100, whole number |
| `location` | No | Display name, up to 100 characters |
| `recordedAt` | No | Must include a timezone. Defaults to now, and can't be more than 5 minutes ahead. Older readings can be sent late |

```json
{
  "reading": {
    "id": 1,
    "recordedAt": "2026-12-26T01:28:35Z",
    "pm25": 62.1,
    "level": "unhealthy",
    "heartRate": 120,
    "activity": "moderate",
    "doseRate": 1.304,
    "location": "Mission District, SF"
  },
  "alert": {
    "id": 1,
    "timestamp": "1:28 AM",
    "date": "Today",
    "createdAt": "2026-12-26T01:28:35Z",
    "pm25": 62.1,
    "level": "unhealthy",
    "reason": "Unhealthy level — move indoors recommended",
    "haptic": "vibration"
  }
}
```

`alert` is `null` unless this reading raised one. When it is present, `haptic` says how the wristband should notify the user.

### GET /api/v1/dashboard

Returns the Home screen data. Poll it to keep the live values current.

```json
{
  "userName": "Jordan Lee",
  "btConnected": true,
  "current": { "id": 1, "pm25": 62.1, "level": "unhealthy", "heartRate": 120, "activity": "moderate", "doseRate": 1.304, "location": "Mission District, SF", "recordedAt": "2026-12-26T01:28:35Z" },
  "exposure": { "cumDose": 7.66, "maxDailyDose": 42, "remaining": 34.34, "percent": 18, "activeHours": 0.5 },
  "hourly": [{ "hour": "00:00", "pm25": null }, { "hour": "01:00", "pm25": 62.1 }],
  "alertCount": 1
}
```

- `current` is the latest reading, or `null` if there are none.
- `exposure` covers today. `percent` stops at 100, and `activeHours` is time with a heart rate above 70.
- `hourly` always has 24 entries, `00:00` to `23:00` (shortened here).
- `alertCount` is the number of logged alerts above the user's current threshold.

### GET /api/v1/history/24h

Returns 24 hourly averages, oldest first, ending with the current hour.

```json
[{ "hour": "02:00", "startsAt": "2026-12-25T02:00:00Z", "pm25": 18.4 }]
```

### GET /api/v1/history/7d

Returns seven days, oldest first, ending today. Each has the average, the peak and the hourly breakdown shown when a day is tapped.

```json
[
  {
    "day": "Mon",
    "date": "2026-12-21",
    "avg": 19.4,
    "peak": 48,
    "level": "moderate",
    "hourly": [{ "hour": "00:00", "pm25": 8.2 }]
  }
]
```

`hourly` always has 24 entries (shortened here).

### GET /api/v1/alerts

Returns the alert log, newest first. Use `limit` (1 to 200, default 50) and `offset` (default 0) to page through it.

```json
{
  "items": [
    {
      "id": 1,
      "timestamp": "2:47 PM",
      "date": "Today",
      "createdAt": "2026-12-26T14:47:00Z",
      "pm25": 62.1,
      "level": "unhealthy",
      "reason": "Unhealthy level — move indoors recommended"
    }
  ],
  "alertCount": 1,
  "sensitivity": "standard",
  "threshold": 35.4
}
```

`date` is `Today`, `Yesterday`, a weekday name for the past week, or a date such as `Dec 12, 2026`.

## How values are calculated

These rules are in `app/air.py` and the frontend displays the results. The frontend keeps its own copy of the PM2.5 levels, sensitivity thresholds and daily limit formula in `App.tsx`, so change those in both places.

| PM2.5 up to | 12 | 35.4 | 55.4 | 150.4 | 250.4 | above |
| --- | --- | --- | --- | --- | --- | --- |
| `level` | `good` | `moderate` | `sensitive` | `unhealthy` | `very-unhealthy` | `hazardous` |

| Heart rate | up to 70 | 71–100 | 101–140 | above 140 |
| --- | --- | --- | --- | --- |
| `activity` | `resting` | `light` | `moderate` | `intense` |
| Breathing rate (L/min) | 7.5 | 15 | 30 | 50 |

- **Dose rate** = PM2.5 × breathing rate × 0.001 × 0.7.
- **Today's dose** adds up dose rate × minutes since the previous reading. A gap counts for at most 10 minutes, so time without the wristband isn't treated as exposure.
- **Daily limit** = 252 × (outdoor hours ÷ 24), reduced by 20% for users under 18 or aged 65 and over.
- **Alerts** are raised when a reading is above the user's threshold. Another alert at the same or a lower level waits 30 minutes, but a worse level alerts immediately.

## Run locally

1. In the Neon console, create a **development branch** so that you don't work on production data. Copy its pooled connection string.
2. Install the dependencies and create your settings file:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   cp .env.example .env.local
   ```

3. Set `DATABASE_URL` and `AIRGUARD_SECRET_KEY` in `.env.local`. Git ignores this file.
4. Start the server at http://127.0.0.1:8000:

   ```bash
   uvicorn app.main:app --reload
   ```

### Settings

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Neon connection string |
| `AIRGUARD_SECRET_KEY` | Yes | Signs access tokens. Changing it signs everyone out |
| `AIRGUARD_CORS_ORIGINS` | In production | Comma-separated frontend addresses. Defaults to port 8443 on localhost |
| `AIRGUARD_TOKEN_TTL_HOURS` | No | How long a sign-in lasts. Defaults to 168 (7 days) |

### Tests

The tests **delete all accounts** in the database they use. Point them at a disposable one, never production:

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL="postgresql://..." python -m pytest
```

## Deploy

1. **Neon:** open your project, choose **Connect**, turn on **Connection pooling** and copy the connection string.
2. **Render:** push this repository, then choose **New > Blueprint** and select it. Render reads `render.yaml`.
3. Enter the two values Render asks for:
   - `DATABASE_URL`: the Neon connection string.
   - `AIRGUARD_CORS_ORIGINS`: the frontend's address, such as `https://your-frontend.example.com`, with no path.

   Render generates `AIRGUARD_SECRET_KEY` itself.
4. After the deploy, open `https://<your-service>.onrender.com/health`. The server only starts if it can reach the database, so a response confirms that both work.

The server creates its tables when it starts. It also upgrades tables made by the previous version of this API and keeps their data. Before the first deploy against a database with real data, create a Neon branch as a backup.

`render.yaml` uses Render's free plan, which sleeps when idle, so the first request afterwards is slow. For lower latency, choose a Render region close to your Neon region **before** creating the service.

## Connecting the frontend

The frontend's API client is `src/api.ts`. It finds this API through one build-time variable:

| Environment | `VITE_API_URL` |
| --- | --- |
| Development | Optional. Defaults to `http://127.0.0.1:8000` |
| Production build | Required, for example `https://your-service.onrender.com` |

Then add the frontend's address to `AIRGUARD_CORS_ORIGINS` here, or the browser will block its requests.

To run both locally, start this server, then run `npm install` and `npm run dev` in the frontend and open http://localhost:8443.

| In the frontend | Endpoint |
| --- | --- |
| Sign In and Create Account | `POST /auth/login`, `POST /auth/signup` |
| Restoring a session, battery level | `GET /me` |
| Home screen, live PM2.5 and Alerts badge | `GET /dashboard`, every 15 seconds while the tab is visible |
| History tabs | `GET /history/7d`, `GET /history/24h` |
| Alerts log | `GET /alerts` (latest 50) |
| Age and outdoor hours | `PATCH /me/profile`, when the field loses focus |
| Sensitivity, alert type, units, wristband toggle | `PATCH /me/settings` |

The app shows "No readings yet" until something sends a reading. To send one by hand:

```bash
API=http://127.0.0.1:8000/api/v1
TOKEN=$(curl -s $API/auth/login -H "Content-Type: application/json" \
  -d '{"email":"you@example.com","password":"secret1"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["accessToken"])')
curl $API/readings -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"pm25":22.4,"heartRate":74,"battery":81,"location":"Mission District, SF"}'
```

## Not included

- **Outside air-quality data.** The Device screen mentions OpenAQ and PurpleAir, but nothing fetches from them. Readings must be sent to `POST /readings`.
- **Bluetooth.** The app or a companion device has to read the wristband and send its readings.
- **Password reset, email verification and login rate limiting.**

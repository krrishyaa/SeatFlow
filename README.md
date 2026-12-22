# SeatFlow

SeatFlow is a Django REST, PostgreSQL, and React/TypeScript application for event seat discovery, timed seat holds, and atomic booking confirmation.

## Architecture

```mermaid
flowchart LR
  UI["React + TypeScript (Vite)"] -->|Session Cookie + CSRF| API["Django REST API (views.py)"]
  API --> SVC["Booking Service (apps/core/services.py)"]
  SVC -->|"SELECT ... FOR UPDATE (EventSeat id order, then Hold)"| PG[("PostgreSQL (SeatFlow)")]
  PG -->|"Partial Unique Constraint: one_live_claim_per_seat"| SC["SeatClaim + Hold + Booking"]
```

The browser only displays state. PostgreSQL holds the truth about every seat. All reservation rules live in [`backend/apps/core/services.py`](backend/apps/core/services.py), while views validate input and return HTTP responses.

## Data Model & Safety Guarantees

- **`Venue` → `VenueZone` → `Seat`** define the reusable physical venue layout.
- **`Event` → `EventSeat`** represent bookable seats (with `price`) for a specific event.
- **`Hold`** tracks a timed reservation (`active`, `confirmed`, `cancelled`, `expired`), storing only the **SHA-256 digest** of a token generated with `secrets.token_urlsafe(32)`.
- **`SeatClaim`** links an `EventSeat` to a `Hold` with a `released_at` timestamp. A PostgreSQL partial unique constraint prevents double booking even if application code has a bug:

```python
models.UniqueConstraint(
    fields=["event_seat"],
    condition=models.Q(released_at__isnull=True),
    name="one_live_claim_per_seat",
)
```

- **`Booking`** has a `OneToOneField` to `Hold`, guaranteeing at most one booking per hold.

## Race Condition Prevention & Lock Order

To prevent double holds and deadlocks, every transaction uses **one lock order**:

1. Lock `EventSeat` rows sorted by `id` (`select_for_update().order_by("id")`).
2. Lock the `Hold` row (`select_for_update()`).

- **Create hold (`POST /api/holds/`)**: locks seats in `id` order, enforces max 6 seats per hold, releases expired unconfirmed claims, rejects with `409` if any live claim remains (no partial holds), then creates `Hold` and `SeatClaim`s.
- **Confirm hold (`POST /api/holds/<id>/confirm/`)**: verifies owner (`404` for other users), locks seats then hold, compares token digest with `hmac.compare_digest`, returns the existing booking on retries, rejects cancelled (`409`) or expired (`410`) holds using server time taken *after* locking, then creates `Booking` and marks the hold `confirmed` (claims stay unreleased).
- **Release hold (`DELETE /api/holds/<id>/`)**: verifies owner (`404` for other users), locks seats then hold, rejects already-confirmed holds (`409`), releases live claims and marks the hold `cancelled` (or `expired`).

## API Endpoints

| Method & Route | Purpose | Key Status Codes |
|---|---|---|
| `GET /api/health/` | Health check | `200` |
| `GET /api/csrf/` | Set CSRF cookie | `200` |
| `POST /api/auth/register/` | Create account & sign in (rate limited) | `201`, `400`, `409`, `429` |
| `POST /api/auth/login/` | Sign in (rate limited) | `200`, `401`, `429` |
| `POST /api/auth/logout/` | Sign out | `204`, `401` |
| `GET /api/auth/me/` | Current user profile | `200`, `401` |
| `GET /api/events/` | List open upcoming events | `200` |
| `GET /api/events/<id>/` | Event detail | `200`, `404` |
| `GET /api/events/<id>/seats/` | Seat map (never exposes holder identity) | `200`, `404` |
| `POST /api/holds/` | Hold up to 6 seats (rate limited) | `201`, `400`, `401`, `409`, `429` |
| `POST /api/holds/<id>/confirm/` | Confirm a hold (idempotent) | `200`, `201`, `400`, `401`, `404`, `409`, `410` |
| `DELETE /api/holds/<id>/` | Release a hold | `200`, `401`, `404`, `409` |
| `GET /api/bookings/` | Own booking history | `200`, `401` |

## Local Setup (PostgreSQL)

### 1. Environment variables

Copy `.env.example` to `.env` (never commit `.env`) and set your local PostgreSQL connection string:

```env
DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@localhost:5432/SeatFlow
DJANGO_SECRET_KEY=replace-with-a-long-random-secret
DJANGO_DEBUG=true
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
CORS_ALLOWED_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
SEAT_HOLD_SECONDS=300
MAX_SEATS_PER_HOLD=6
```

`backend/config/settings.py` automatically loads the root `.env` file if present (without overriding existing environment variables).

### 2. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

Demo account seeded by `seed_demo`: `demo@seatflow.local` / `demo-password-123`.

Django Admin is available at `http://127.0.0.1:8000/admin/` with all models (`Venue`, `VenueZone`, `Seat`, `Event`, `EventSeat`, `Hold`, `SeatClaim`, `Booking`) registered.

### 3. Frontend

```powershell
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5174`. The Vite development server forwards `/api` requests to the backend at `http://127.0.0.1:8001`.

For the repaired local SQLite database, start the backend from the project root with `./backend/start-local.ps1`. This uses `backend/db-seatflow-local.sqlite3`. For PostgreSQL, use the configured database and run `python manage.py runserver 127.0.0.1:8001` from `backend`.

DevSphere uses frontend port 5173 and backend port 8000. SeatFlow uses frontend port 5174 and backend port 8001. If the API is hosted elsewhere, set `VITE_API_URL` to its full API base URL before starting or building the frontend.

## Verified Test Results

Run against local PostgreSQL 18 (`SeatFlow` database, Python 3.14.11, Django 6.1.4):

- **Backend (`python manage.py test apps.core -v 2`)**: **14 passed, 0 failed, 0 skipped** (27.421s)
  - 100 concurrent users requesting 1 seat (20-worker pool): `held=1, conflicts=99, live_claims=1, elapsed=2.820s`
  - Overlapping multi-seat requests in reverse order: no deadlock, no partial hold (`2` live claims belonging to `1` hold)
  - 5 concurrent identical confirmations: `1` booking created
  - Direct DB partial unique constraint `one_live_claim_per_seat`: rejects second live claim with `IntegrityError`
  - Expired hold reclaim, wrong token / post-expiry confirm (`410`), cross-user confirm/release (`404`), max 6 seats (`400`), unauthenticated endpoints (`401`), seat map holder privacy
- **Frontend (`npm test`)**: **4 passed, 0 failed** (Vitest)
  - Upcoming event discovery
  - Seat map loading, zone switching, and auth prompt
  - `409` conflict message and automatic seat map refresh
  - Full sign-in → hold countdown from `expires_at` → confirm button disabled while submitting → booking receipt → booking history

## CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs backend checks, migrations, PostgreSQL concurrency tests, `pip-audit`, frontend tests/lint/build, `npm audit`, and `gitleaks` on every push to `main` and every pull request.

## Deployment Notes

- **API + PostgreSQL**: Deploy `backend/` on Render (or equivalent) with `DJANGO_DEBUG=false`, a strong `DJANGO_SECRET_KEY`, explicit `DJANGO_ALLOWED_HOSTS` and `CORS_ALLOWED_ORIGINS`, and managed PostgreSQL (`DATABASE_URL`). Run `python manage.py migrate` during deploy. `seed_demo` skips creating the demo user when `DJANGO_DEBUG=false` unless you explicitly set `SEED_DEMO_USER=true` and `DEMO_USER_PASSWORD`.
- **Frontend**: Deploy `frontend/` on Vercel with `VITE_API_URL` pointing to the deployed API URL.
- When `DJANGO_DEBUG=false`, session and CSRF cookies automatically enable `Secure`, `HttpOnly`, and `SameSite=Lax`.

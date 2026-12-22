# SeatFlow — Phase 4 Handoff (`HANDOFF.md`)

**Branch:** `fix/phase4-audit-remediation`
**Date:** 2026-12-22
**Base commit:** `6176d94087208ec4ed2f958628e9f0427a7e5b1c` (`main`)

---

## How to Run the Tests & Scans

### 1. Backend tests (PostgreSQL — authoritative)

Ensure `.env` (or environment variables) points `DATABASE_URL` to a local PostgreSQL instance. Django automatically creates and destroys a throwaway `test_<db>` database.

```powershell
cd backend
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test apps.core -v 2
```

(On SQLite, `DATABASE_URL=sqlite:///:memory:` skips the 5 concurrency tests in `test_postgres_concurrency.py` because SQLite lacks `SELECT ... FOR UPDATE` and `pg_advisory_xact_lock`.)

### 2. Production settings check

```powershell
cd backend
$env:DJANGO_DEBUG="false"
$env:DJANGO_SECRET_KEY="<50+ char random value>"
$env:DJANGO_ALLOWED_HOSTS="seatflow.example.com"
$env:DJANGO_SECURE_SSL_REDIRECT="true"
$env:DJANGO_SECURE_HSTS_PRELOAD="true"
.\.venv\Scripts\python.exe manage.py check --deploy --fail-level WARNING
```

### 3. Frontend tests, lint, and production build

```powershell
cd frontend
npm.cmd test
npm.cmd run lint
npm.cmd run build
```

### 4. End-to-end browser booking test

Start Django against a throwaway PostgreSQL database (`DJANGO_DEBUG=true` over HTTP localhost so cookies do not require HTTPS, `migrate` + `seed_demo` applied) on `127.0.0.1:8001` and Vite preview/dev on `127.0.0.1:5174`, then run:

```powershell
node e2e/booking.mjs
```

Optional env vars: `E2E_BASE_URL` (default `http://127.0.0.1:5174`), `E2E_CDP_PORT` (default `9222`), `CHROME_PATH` (auto-detects Playwright Chromium cache, Chrome, and Edge).

### 5. Security scans

```powershell
# gitleaks (installed via winget: Gitleaks.Gitleaks 8.30.1; ensure Git is on PATH)
$env:PATH = "C:\Program Files\Git\cmd;" + $env:PATH
gitleaks git . --redact --no-banner

# pip-audit & semgrep (installed in scratch venv during review; or install in a dedicated tools venv)
pip-audit -r backend\requirements.txt
$env:SEMGREP_SEND_METRICS = "off"
$env:PYTHONUTF8 = "1"
semgrep scan --config p/owasp-top-ten --config p/django --config p/typescript --no-git-ignore --exclude migrations --exclude __pycache__ --error backend/apps backend/config frontend/src e2e

# npm audit
cd frontend
npm.cmd audit --audit-level=high
```

---

## Latest Verified Results

- **Backend (PostgreSQL 18, throwaway `test_SeatFlow`):** **39 passed, 0 failed, 0 skipped** (`71.018s`)
  - `100` users / `1` seat (`max_workers=20` waves): `held=1, conflicts=99, live_claims=1, elapsed=2.826s`
  - `makemigrations --check --dry-run`: `No changes detected`
- **Frontend (Vitest / oxlint / Vite):** **9 passed, 0 failed**; `oxlint`: **0 errors, 0 warnings**; `tsc -b && vite build`: **passed**
- **E2E (`node e2e/booking.mjs` cross-origin `127.0.0.1:15174` → `127.0.0.1:18001` on throwaway PG `seatflow_e2e_tmp`):** **PASS** (`register -> hold (05:00) -> confirm (0D6C28DBF1, A1) -> My bookings persisted after reload`; throwaway DB dropped)
- **Security scans:**
  - `semgrep` (`229` rules, `25` files): **0 findings** (exit `0`)
  - `gitleaks` (`23` commits): **0 leaks** (exit `0`, with `.gitleaksignore` for 1 false positive parameter name `idempotency_key=""`)
  - `pip-audit`: **No known vulnerabilities found** (exit `0`)
  - `npm audit --audit-level=high`: **0 vulnerabilities** (exit `0`)

---

## What Was Fixed (One Finding Per Commit)

| Commit | Finding | Summary |
|---|---|---|
| `4ecffce` | Phase 2 baseline | Added repeated 3-seat overlap PG test, countdown tick/expiry Vitest test, `e2e/booking.mjs`, CI E2E/Semgrep, and `REVIEW.md` |
| `94a3656` | **SF-01 (High)** | TDD red → green: replaced `ScopedRateThrottle` with `SimpleRateThrottle` so auth (`10/min`) and hold (`30/min`) throttles actually enforce `429` |
| `09706cf` | **SF-02 (High)** | TDD red → green: locked all sibling seats of expired/stuck holds in ascending ID order and released every claim; added non-destructive migration `0003_release_stuck_expired_claims.py` |
| `8091b12` | **SF-03 (Medium)** | Added `validate_email`, 150-char email limit (fixes PG `DataError` 500), password length 8–128, and Django `validate_password()` |
| `7baeb48` | **SF-04 (Medium)** | Enforced CSRF (`CookieSessionAuthentication().enforce_csrf(request)`) on anonymous `POST /api/auth/register/` and `POST /api/auth/login/` |
| `582cdf8` | **SF-05 (Medium)** | Wrapped booking create in savepoint; cross-hold `Idempotency-Key` reuse returns `409 idempotency_key_reused` |
| `086ba02` | **SF-06 (Medium)** | Rejected non-dict JSON bodies, coerced/non-string fields, booleans, floats, and non-positive integer IDs with `400` |
| `650ecc2` | **SF-07 (Medium)** | Defaulted `DJANGO_DEBUG` to `false`; rejected weak/placeholder `SECRET_KEY` and `*` host when `not DEBUG`; added HSTS/SSL/proxy headers, `conn_health_checks=True`, and port `5174` CORS defaults |
| `6121a43` | **SF-08 (Medium)** | Set `DRF_NUM_PROXIES=0`, added optional `REDIS_URL` cache backend, split `holds_read` (`60/min`) from `holds` (`30/min`), and throttled `confirm`, `release`, and `cancel_user_booking` |
| `e91b876` | **SF-09 (Medium)** | Caught `IntegrityError` on `User.objects.create_user` and returned `409` |
| `4db0c39` | **SF-10 (Medium)** | Guarded `seed_demo` demo account creation behind `DEBUG=true` or `SEED_DEMO_USER=true` + `DEMO_USER_PASSWORD`; updated `README.md` |
| `42635db` | **SF-11 (Medium)** | Added PostgreSQL `pg_advisory_xact_lock` keyed on `(user.pk, event_id)` before `EventSeat` locks to enforce 6 active held seats per user per event across concurrent disjoint holds |
| `b6d86ed` | **SF-12 (Medium)** | Omitted seats missing `EventSeat` inventory from `seat_map` |
| `373c38c` | **SF-13 (Medium)** | Moved `timezone.now()` in `create_hold` to after acquiring `EventSeat` row locks |
| `a9ef2f5` | **SF-14 (Medium)** | Returned `409 event_started` when cancelling a booking after `event.start_time <= now` |
| `3015234` | **SF-15 (Low)** | Generated one `Idempotency-Key` per hold and preserved `hold` state on transient errors (`0`, `5xx`, `429`) |
| `a943d08` | **SF-16 (Low)** | Eliminated N+1 queries in `seat_map` (`5` queries for 5 zones) and `my_bookings` (`4` queries for 4 bookings) |
| `3036cff` | **SF-17 (Low)** | Added `event_seat_price_non_negative` constraint (`0004`), `SeatClaim.clean()` event-match check, and `booking_reference` collision retry loop |
| `9b2ea30` | **SF-18 (Low)** | Cleared both `oxlint` warnings, used `event.venue.timezone`, positioned seats via `gridRow`/`gridColumn`, added modal `role="dialog"` + Escape close, added brand `preventDefault()`, reused existing CSRF cookie, and scoped `minLength` to register |
| `a5f8817` | **SF-19 (Low)** | Pinned all GitHub Actions to dereferenced commit SHAs and added `check --deploy --fail-level WARNING` in CI |
| `fd06efa` | **SF-22 (High, E2E find)** | Added `idempotency-key` to `CORS_ALLOW_HEADERS` so cross-origin `POST /api/holds/<id>/confirm/` preflight succeeds |
| `a8a5923` | **SF-20 / SF-21 (Info)** | Updated `README.md` (`max_workers=20` wave caveat + fresh results), `docs/API_DOCUMENTATION.md`, `docs/ARCHITECTURE.md`, `docs/DATABASE_SCHEMA.md`, CI Semgrep explicit target paths, and `.gitleaksignore` |

Rate limits remain **enabled** in `config/settings.py`; tests only call `cache.clear()` in `setUp`/`tearDown`.

---

## What Still Needs Attention / Open Items

1. **Apply migrations to your local `SeatFlow` PostgreSQL database:** Read-only inspection showed **2 pre-existing stuck `SeatClaim` rows** (`hold.status = 'expired'`, `released_at IS NULL`) in your local `SeatFlow` DB (and `0` negative prices; `db-seatflow-local.sqlite3` had `0` stuck claims). I did **not** mutate your live `SeatFlow` DB directly. Running `python manage.py migrate` applies `0003_release_stuck_expired_claims.py` and `0004_eventseat_event_seat_price_non_negative.py` to clear those 2 stuck seats safely.
2. **Existing dev servers on `127.0.0.1:8001` and `127.0.0.1:5174`:** PID `30080` (`python.exe`) and PID `32808` (`node.exe`) were already listening during testing and were left untouched. Restart them after migrating so they load the Phase 4 code and updated migrations.
3. **GitHub Actions CI status:** Check whether `fix/phase4-audit-remediation` pushed cleanly and inspect its Actions run (note: `gitleaks/gitleaks-action` runs free on personal repos; org repos require `GITLEAKS_LICENSE`).
4. **Left intentionally unchanged:**
   - `docs/MILESTONE_1_REPORT.md` (kept as a historical milestone snapshot).
   - Untracked empty directories under `backend/apps/{accounts,bookings,common,events,seating,venues}` and stale `.pyc` files under `backend/apps/core/migrations/__pycache__/`.
   - `backend/requirements.txt` remains range-pinned without hashes (optional future hardening: `pip-compile --generate-hashes`).
   - CI tests Python `3.13` / Postgres `16` while local dev ran Python `3.14` / Postgres `18`.
   - `test_100_users_request_one_seat` runs 100 attempts in waves of 20 workers (`Barrier(20)`) to stay under PostgreSQL's default `max_connections=100`.
5. **Uncertainties / production reminders:**
   - **Multi-worker caching:** Without `REDIS_URL`, throttling uses per-process `LocMemCache` (not shared across Gunicorn workers or restarts).
   - **Reverse proxy IP detection:** `DRF_NUM_PROXIES` defaults to `0` (safe locally). On Render / behind a single proxy, set `DRF_NUM_PROXIES=1` so throttling keys off the real client IP rather than the proxy IP.
   - **HSTS preload:** `DJANGO_SECURE_HSTS_PRELOAD` defaults to `false` to avoid accidental irreversible preload submission; opt in only once HTTPS is confirmed across all subdomains.
   - **Client clock skew:** The browser countdown computes remaining time from `Date.now()` vs server `expires_at`; if a user's device clock is skewed ahead, the UI may clear the hold early (server remains authoritative).
   - **Database-level cross-event `SeatClaim` constraint:** Enforced via `services.py` and `SeatClaim.clean()`, not yet by a PostgreSQL trigger/composite FK.

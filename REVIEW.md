# SeatFlow — Audit, Test & Security Review (`REVIEW.md`)

**Date:** 2026-12-22
**Reviewed commit:** `6176d94087208ec4ed2f958628e9f0427a7e5b1c` (`main`)
**Environment:** Windows, Python 3.14 (`backend/.venv`), Django 6.1.4, DRF 3.18.3, PostgreSQL 18 (local, throwaway DBs only), Node v26.15.1, Vitest 5.1.2, Chrome/Chromium (`ms-playwright\chromium-1255`).
**Application code changes made in Phases 1–3:** **None.** Only tests (`backend/apps/core/test_postgres_concurrency.py`, `frontend/src/App.test.tsx`, `e2e/booking.mjs`) and CI (`.github/workflows/ci.yml`) were added/updated.

> [!NOTE]
> **Phase 4 complete on branch `fix/phase4-audit-remediation`.** All High, Medium, and Low findings (**SF-01**–**SF-19**), Info doc updates (**SF-20**–**SF-21**), and a cross-origin CORS preflight bug discovered during live E2E testing (**SF-22**) have been fixed one finding per commit with tests. See [HANDOFF.md](HANDOFF.md) for verification results, run instructions, and open caveats.

---

## Phase 1: Audit Summary

### Existing App & Test Execution

- **Backend system check (SQLite in-memory):** `manage.py check` -> `System check identified no issues (0 silenced).`
- **Migrations drift check:** `manage.py makemigrations --check --dry-run` -> `No changes detected`.
- **Existing backend tests on SQLite (`:memory:`):** `Ran 16 tests in 5.065s — OK (skipped=3)`.
  - **Why 3 tests were skipped on SQLite:** All 3 tests in `backend/apps/core/test_postgres_concurrency.py` are decorated with `@skipUnlessDBFeature("has_select_for_update")` and guard `if connection.vendor != "postgresql": self.skipTest(...)`. SQLite does not support `SELECT ... FOR UPDATE` row-level locking, so concurrency locking tests cannot meaningfully pass on SQLite. (Prior docs mentioned "1 skipped" because earlier revisions had only 1 concurrency test.)
- **Existing backend tests on PostgreSQL 18 (throwaway `test_SeatFlow`):** `Ran 16 tests in 30.369s — OK` (`0` skipped).
  - `test_100_users_request_one_seat`: `held=1, conflicts=99, live_claims=1, elapsed=2.827s`.
- **Frontend tests/lint/build (baseline):**
  - `npm.cmd test`: `6 passed (6)`.
  - `npm.cmd run lint`: `0` errors, `2` warnings (`react(set-state-in-effect)` at `frontend/src/App.tsx:185` and `:198`).
  - `npm.cmd run build`: succeeded (`tsc -b && vite build`).
- **Live app smoke check (throwaway PostgreSQL DB `seatflow_audit_tmp`, dropped immediately after):**
  - `migrate` + `seed_demo` succeeded; `GET /api/health/` -> `200`; `GET /api/events/` -> `3` upcoming events.
  - Full browser E2E against `runserver 127.0.0.1:8001` + `vite preview 127.0.0.1:5174` succeeded (see Phase 2).
- **Django deploy check (`DJANGO_DEBUG=false`):**
  - With `.env` `DJANGO_SECRET_KEY`: 2 warnings (`security.W004` `SECURE_HSTS_SECONDS`, `security.W008` `SECURE_SSL_REDIRECT`).
  - With fallback `DJANGO_SECRET_KEY`: 3 warnings (`security.W004`, `security.W008`, `security.W009`).

### Requirements Comparison

| Requirement | Status | Notes |
|---|---|---|
| All-or-nothing holds | **Partial** | `create_hold` locks all requested seats inside `transaction.atomic()` and rejects with `409` if any live claim remains (no partial holds on conflict). **However**, see **SF-02**: partial expiry releases only requested seats of an expired multi-seat hold and leaves sibling seats permanently locked. |
| DB constraint: one live claim per seat | **Pass** | `SeatClaim` has `UniqueConstraint(fields=["event_seat"], condition=Q(released_at__isnull=True), name="one_live_claim_per_seat")` in `backend/apps/core/models.py:133-137` and migration `0001_initial.py:170`. Verified by `IntegrityError` test on PostgreSQL. |
| Consistent lock order | **Pass** | `create_hold`, `release_hold`, `confirm_booking`, and `cancel_booking` all lock `EventSeat` rows sorted by ascending `id` first, then `Hold` (sorted by `id` in `create_hold`), then `Booking` in `cancel_booking`. Minor gap: `create_hold` reads `now` before acquiring locks (**SF-13**). |
| Hashed hold tokens | **Pass** | Tokens use `secrets.token_urlsafe(32)` (256-bit entropy), stored only as hex SHA-256 `token_digest`, compared with `hmac.compare_digest`. Unsalted SHA-256 is appropriate here because tokens are high-entropy CSPRNG values, not user passwords. |
| Expiry checked on the server | **Partial** | `confirm_booking` checks `expires_at <= now` *after* locking using server time. `create_hold` checks expiry on every request, **but** reads `now` *before* acquiring locks (**SF-13**) and fails to release sibling claims of an expired multi-seat hold (**SF-02**). |
| Idempotent confirm | **Partial** | Double confirm on the same hold returns the existing `Booking` (`200`), backed by `OneToOneField(Hold)` and concurrency test (`5` parallel confirms -> `1` booking). **However**, reusing an `Idempotency-Key` across two different holds crashes with unhandled `IntegrityError` (**SF-05**), and the frontend regenerates `Idempotency-Key` on every click (**SF-15**). |
| Users cannot touch others' data | **Pass** | `confirm_booking`, `release_hold`, `cancel_booking` filter by `user=user` and return `404` for other users' records. `GET /api/holds/` and `GET /api/bookings/` filter by `user=request.user`. `GET /api/events/<id>/seats/` exposes no holder identity. |

---

## Phase 2: Tests Added & Results (PostgreSQL)

| Requirement | Test | Result |
|---|---|---|
| 100 users request 1 seat (PostgreSQL) | `backend/apps/core/test_postgres_concurrency.py::test_100_users_request_one_seat` (existing, caveat **SF-20**) | **PASS** (`held=1, conflicts=99, live_claims=1, elapsed=3.541s`) |
| Overlapping seats in reverse order, no deadlock, no partial hold (PostgreSQL) | Existing `test_overlapping_multiseat_requests_in_reverse_order_no_deadlock` + **added** `test_overlapping_3seat_reverse_and_partial_overlap_repeated` (5 rounds: 3-seat reverse + 2-seat partial overlap) | **PASS** |
| Expiry, wrong token, another user's hold, double confirm (PostgreSQL) | Existing suite in `backend/apps/core/tests.py` + `test_same_confirmation_sent_concurrently_creates_one_booking` | **PASS** (`17/17` total, `0` skipped, `53.895s` on PG 18) |
| Frontend conflict & countdown tests | Existing conflict test + **added** `ticks the hold countdown down from server expires_at and clears expired holds` in `frontend/src/App.test.tsx` (fake timers: `00:05` → `00:03` → cleared + notice + map refresh) | **PASS** (`7/7`, `oxlint` 0 errors / 2 warnings, `build` passed) |
| End-to-end booking test (real browser + PG) | **Added** `e2e/booking.mjs` (zero-dependency Node CDP + headless Chromium: discover → select `A1` → register → hold + countdown → confirm → receipt → `My bookings` → full reload persistence) | **PASS** (`register -> hold (05:00) -> confirm (84F6551A69, A1) -> My bookings persisted after reload`; throwaway `seatflow_e2e_tmp` dropped) |
| GitHub Actions CI | **Updated** `.github/workflows/ci.yml`: added `permissions: contents: read`, `makemigrations --check --dry-run`, `e2e` job (Postgres 16 + live Django + Vite preview + `node e2e/booking.mjs`), and `semgrep` step in `security` job | **Updated locally (not yet executed on GitHub)** |

---

## Phase 3: Security Scans & Code Review

### Scanner Execution Status

| Tool | Status | Result |
|---|---|---|
| `npm audit` | **Ran** (`frontend/`) | `0` vulnerabilities across `193` dependencies (`prod: 4, dev: 190, optional: 86, peer: 11`). |
| `semgrep` | **Could not run** | Not installed locally (absent from `PATH` and `backend/.venv`). Added to `.github/workflows/ci.yml` for CI execution. |
| `gitleaks` (incl. history) | **Could not run** | Not installed locally (absent from `PATH`). Configured in `.github/workflows/ci.yml` (`fetch-depth: 0`). |
| `pip-audit` | **Could not run** | Not installed locally (absent from `backend/.venv` and `PATH`). Already configured in `.github/workflows/ci.yml`. |
| Supplementary Git history regex scan | **Ran** (NOT a substitute for `gitleaks`) | Checked all 3 commits without printing matched values. Only expected placeholders/test strings matched (`.env.example`, CI throwaway credentials, `seed_demo.py`, test files, settings fallback, variable assignments in `views.py`/`App.tsx`). Confirmed `.env` and `*.sqlite3` were never committed in Git history. Local `.env` contains keys `DATABASE_URL`, `DJANGO_SECRET_KEY` (67 chars), `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `SEAT_HOLD_SECONDS`, `MAX_SEATS_PER_HOLD`. |

### Security Area Review

- **Authentication:** Django session auth (`CookieSessionAuthentication` returning `401`). Strong password hashing (Django default PBKDF2), CSPRNG hold tokens. Gaps: weak passwords & malformed/oversized emails accepted on registration (**SF-03**), concurrent duplicate signup race (**SF-09**), hardcoded demo password advised in deploy docs (**SF-10**).
- **Access control:** Good user scoping on holds, confirm, release, cancel, and booking history; `404` avoids disclosing other users' record existence; seat map never leaks holder identity. Gap: unlimited active holds per user enables venue hoarding (**SF-11**).
- **CSRF:** Protected for authenticated session requests via DRF `SessionAuthentication.enforce_csrf()`. **Gap:** anonymous `POST /api/auth/login/` and `POST /api/auth/register/` bypass CSRF completely (**SF-04**).
- **CORS:** Explicit allowlist (`CORS_ALLOWED_ORIGINS`), `CORS_ALLOW_CREDENTIALS = True`, `CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS`. Gap: default port `5173` doesn't match SeatFlow's Vite port `5174` (**SF-07**).
- **Rate limits:** **Completely broken** (**SF-01**); plus proxy-header spoofing, `LocMemCache`, and missing throttles on other endpoints (**SF-08**).
- **Input validation:** Missing `validate_password()`, email format/length validation, non-dict JSON guard, strict int check for `seat_ids`/`event_id`, and string check for `idempotency_key`/`hold_token` (**SF-03**, **SF-06**).
- **Production settings:** Fail-open `DEBUG` default, insecure `SECRET_KEY` fallback, missing HSTS / SSL redirect / proxy SSL header / `CONN_HEALTH_CHECKS` (**SF-07**).

---

## Findings (Ordered by Severity)

### SF-01 — High: Rate limiting is completely disabled on all endpoints
- **Files:** `backend/apps/core/views.py:16-22, 37, 56, 176`
- **Proof:** `AuthRateThrottle` and `HoldRateThrottle` subclass DRF `ScopedRateThrottle` and set class attribute `scope`, but DRF's `ScopedRateThrottle.allow_request()` overwrites `self.scope = getattr(view, "throttle_scope", None)` and returns `True` when `view.throttle_scope` is absent. Because `@throttle_classes([...])` does not set `throttle_scope`, **zero requests are ever throttled**. Executed proof:
  - 12 consecutive `POST /api/auth/login/` requests (limit `10/minute`): `[401, 401, 401, 401, 401, 401, 401, 401, 401, 401, 401, 401]` (0 `429`s).
  - 35 consecutive `GET /api/holds/` requests (limit `30/minute`): `{200}` (0 `429`s).
- **Proposed fix:** Subclass `SimpleRateThrottle` directly (reading `scope` from the class and implementing `get_cache_key`) instead of `ScopedRateThrottle`, and add tests asserting `429` on the 11th auth request and 31st hold write request.

### SF-02 — High: Partial hold expiry permanently locks sibling seats
- **File:** `backend/apps/core/services.py:79-102`
- **Proof:** When an expired multi-seat hold `[A1, A2]` is reclaimed by a request for only `[A1]`, line 95 filters `SeatClaim` by `event_seat_id__in=event_seat_ids` (releasing only `A1`), while line 99 marks the whole `Hold` as `EXPIRED`. Subsequent requests for `[A2]` ignore the live claim because line 83 only reclaims claims whose hold has `status == Hold.Status.ACTIVE`. Executed proof:
  - `[1] Partial expiry: old_hold.status=expired, A2 live claim exists=True, seat_map(A2)=AVAILABLE, hold(A2)=FAILED (409 conflict)`.
- **Proposed fix:** Before releasing an expired hold's claims, collect **all** `event_seat_id`s belonging to `expired_hold_ids`, lock them in ascending `id` order together with requested seats (preserving strict lock order — or release **all** claims of `locked_expired_ids` only after locking all their seats; simplest safe option: re-lock union of seat IDs or only mark a hold `EXPIRED` when it has no remaining unreleased claims, and update line 83 to also reclaim `claim.hold.status == Hold.Status.EXPIRED`!). Actually best: lock all seats of the expired holds (ascending `id`), release all claims for `locked_expired_ids`, then mark `locked_expired_ids` as `EXPIRED` — zero dangling live claims ever. Add regression test on PostgreSQL.

### SF-03 — Medium: Weak registration validation and HTTP 500 `DataError` on long emails
- **File:** `backend/apps/core/views.py:38-51`
- **Proof:** `AUTH_PASSWORD_VALIDATORS` is configured in `settings.py` but never invoked in `register()`. Email validation checks only `"@" not in email` and imposes no max length (`User.username` is `VARCHAR(150)`). Executed proofs:
  - SQLite: `POST /api/auth/register/` with `email="@"`, `password="password"` -> `201 Created`.
  - PostgreSQL 18 (`seatflow_audit_tmp`): `POST /api/auth/register/` with 156-char email -> **unhandled `django.db.utils.DataError: value too long for type character varying(150)` (HTTP 500)**.
- **Proposed fix:** Validate email with Django's `validate_email` and enforce `len(email) <= 150`, enforce `len(password) <= 128` (prevents PBKDF2 DoS) and call `django.contrib.auth.password_validation.validate_password(password, user=User(username=email, email=email, first_name=name))`, returning `400` with validation messages. Also require `isinstance` string inputs (see **SF-06**).

### SF-04 — Medium: Login and registration endpoints lack CSRF protection
- **Files:** `backend/apps/core/auth.py:4-8`, `backend/apps/core/views.py:35-63`
- **Proof:** DRF's `APIView.as_view()` wraps every `@api_view` with `csrf_exempt`, bypassing `CsrfViewMiddleware`. `SessionAuthentication.authenticate()` only calls `self.enforce_csrf(request)` when `request.user` is already authenticated and active. Executed proof with `APIClient(enforce_csrf_checks=True)` and no CSRF token:
  - `POST /api/auth/login/` -> `200`.
  - `POST /api/auth/register/` -> `201`.
  This enables login CSRF (an attacker site can sign a victim into an attacker-controlled SeatFlow session).
- **Proposed fix:** Wrap `register` and `auth_login` with Django's `csrf_protect` (via `@method_decorator` or explicit `CSRFCheck` call) since the React frontend already fetches `/api/csrf/` and sends `X-CSRFToken` on every non-GET request. Add tests with `enforce_csrf_checks=True` verifying `403` without token and `200`/`201` with valid token.

### SF-05 — Medium: Reusing `Idempotency-Key` across two holds crashes with `IntegrityError` (HTTP 500)
- **File:** `backend/apps/core/services.py:228-235`
- **Proof:** `Booking` has `UniqueConstraint(fields=["user", "idempotency_key"], condition=Q(idempotency_key__gt=""))`, but `confirm_booking` only checks `hold.status == Hold.Status.CONFIRMED` and does not handle `IntegrityError` when the same user sends an already-used `Idempotency-Key` for a *different* hold. Executed proof:
  - `[3] Duplicate Idempotency-Key across holds: UNHANDLED IntegrityError: UNIQUE constraint failed: core_booking.user_id, core_booking.idempotency_key`.
- **Proposed fix:** Catch `IntegrityError` around `Booking.objects.create(...)`: if an existing booking with `(user, idempotency_key)` exists, raise `ReservationError(..., "idempotency_key_reused", status_code=409)` (or return the existing booking only if it belongs to the same hold; returning `409` on cross-hold reuse avoids masking a mismatched confirmation). Add regression test.

### SF-06 — Medium: Missing JSON type validation causes HTTP 500 and silent coercions
- **Files:** `backend/apps/core/views.py:39-41, 58-59, 199-200, 211-219`, `backend/apps/core/services.py:27`
- **Proof:** Executed proofs:
  - `POST /api/auth/login/` with JSON body `["bad"]` -> **HTTP 500 `AttributeError: 'list' object has no attribute 'get'`**.
  - `create_hold(..., seat_ids=[True])` -> `bool` passed `int(True) == 1` and locked Seat #1 (raised conflict instead of `400`).
  - `create_hold(..., seat_ids=[seat_id + 0.9])` -> silently truncated float to `[1]` and succeeded.
  - `POST /api/holds/<id>/confirm/` with `idempotency_key: ["k"]` -> `201`, persisted literal string `"['k']"`.
- **Proposed fix:** Validate `isinstance(request.data, dict)` (return `400` otherwise); enforce `type(v) is int and v > 0` for `event_id` and every element of `seat_ids`; require `isinstance(..., str)` for `email`, `password`, `name`, `hold_token`, and `idempotency_key`. Add unit tests for each malformed type.

### SF-07 — Medium: Fail-open production settings and port mismatch
- **Files:** `backend/config/settings.py:24-26, 68-73, 90-103`, `.env.example:6`
- **Proof:**
  - `DEBUG` defaults to `"true"` when `DJANGO_DEBUG` is unset.
  - `SECRET_KEY` falls back to `"local-only-change-before-deploy"` even when `DEBUG=False` (`manage.py check --deploy` flags `security.W009`).
  - `manage.py check --deploy` with `DJANGO_DEBUG=false` flags `security.W004` (`SECURE_HSTS_SECONDS`) and `security.W008` (`SECURE_SSL_REDIRECT`).
  - No `SECURE_PROXY_SSL_HEADER` (required behind Render/reverse proxies so Django knows requests arrived over HTTPS).
  - `DATABASES["default"]` sets `conn_max_age=600` without `conn_health_checks=True`.
  - No guard rejecting `ALLOWED_HOSTS = ["*"]` when `DEBUG=False`.
  - Default `CORS_ALLOWED_ORIGINS` is `http://localhost:5173` while SeatFlow's Vite server runs on `5174`.
- **Proposed fix:** Default `DEBUG` to `false` (keep `DJANGO_DEBUG=true` in `.env.example`); raise `ImproperlyConfigured` when `not DEBUG` and `DJANGO_SECRET_KEY` is missing, weak (`< 50` chars), or the placeholder, or if `"*"` is in `ALLOWED_HOSTS`; add env-configurable `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS`, `SECURE_HSTS_INCLUDE_SUBDOMAINS`, `SECURE_HSTS_PRELOAD`, and `SECURE_PROXY_SSL_HEADER` when `not DEBUG`; enable `conn_health_checks=True`; update default `CORS_ALLOWED_ORIGINS` and `.env.example` to `http://localhost:5174,http://127.0.0.1:5174`.

### SF-08 — Medium: Throttle hardening gaps (`NUM_PROXIES`, cache backend, coverage)
- **Files:** `backend/config/settings.py:104-111`, `backend/apps/core/views.py:16-22, 174-270`
- **Proof:**
  - Inspected installed DRF 3.18.3 `BaseThrottle.get_ident()`: when `NUM_PROXIES` is unset (`None`), DRF uses the full `X-Forwarded-For` header verbatim — clients can rotate `X-Forwarded-For` per request to bypass IP-based throttles completely.
  - `settings.CACHES` uses default `LocMemCache` (per-worker, non-shared across Gunicorn workers, cleared on restart).
  - `confirm`, `release`, `cancel_user_booking`, and read endpoints have no throttle classes.
  - `GET /api/holds/` and `POST /api/holds/` share the same `holds` bucket so polling eats hold creation quota.
- **Proposed fix:** Set `NUM_PROXIES` from env (default `0` locally, `1` behind a single reverse proxy); support `CACHE_URL` / Redis cache backend via env (documenting `LocMemCache` single-process limit for local dev); separate `hold_create` throttle from `GET /api/holds/` and add reasonable throttles on `confirm`, `release`, and `cancel_user_booking`.

### SF-09 — Medium: Concurrent duplicate registration raises unhandled `IntegrityError` (HTTP 500)
- **File:** `backend/apps/core/views.py:47-49`
- **Proof:** Check-then-insert (`if User.objects.filter(username=email).exists(): ... User.objects.create_user(...)`) is not wrapped in `try/except IntegrityError`. Two parallel signups for the same email race past `.exists()` and the loser hits a unique constraint error (500).
- **Proposed fix:** Wrap `User.objects.create_user(...)` in `except IntegrityError:` and return `409 {"detail": "An account with this email already exists."}`. Add regression test (mocked or threaded on PostgreSQL).

### SF-10 — Medium: `seed_demo` seeds hardcoded password and README advises running it in production
- **Files:** `backend/apps/core/management/commands/seed_demo.py:73-81`, `README.md:133`
- **Proof:** `seed_demo.py` unconditionally creates `demo@seatflow.local` with hardcoded password `demo-password-123` (no `DEBUG` / env flag guard). `README.md:133` says to run `python manage.py seed_demo` during deploy with `DJANGO_DEBUG=false`.
- **Proposed fix:** Only create the demo account when `settings.DEBUG` is `True` or an explicit `SEED_DEMO_USER=true` flag is set (reading optional `DEMO_USER_PASSWORD` from env), and update `README.md` deployment notes.

### SF-11 — Medium: No per-user cap on concurrent active holds (venue hoarding)
- **File:** `backend/apps/core/services.py:24-34`
- **Proof:** `MAX_SEATS_PER_HOLD = 6` limits only a *single* request, not total active held seats per user. Executed proof:
  - `[10] Multiple active holds by same user on same event: 9 seats held simultaneously (MAX_SEATS_PER_HOLD=6)`.
  A single user can lock out an entire venue with repeated 6-seat holds.
- **Proposed fix:** Inside `create_hold`'s transaction (after releasing expired holds), enforce a per-user active held seat cap per event (e.g., `MAX_SEATS_PER_HOLD`, configurable via `MAX_ACTIVE_HELD_SEATS_PER_USER_PER_EVENT`). Add regression test.

### SF-12 — Medium: Seat map displays uninventoried seats as `AVAILABLE`
- **File:** `backend/apps/core/views.py:146-147`
- **Proof:** `state = "AVAILABLE" if es is None else claim_status_by_event_seat.get(es.id, "AVAILABLE")`. Executed proof:
  - `[2] Missing EventSeat: seat_map(A3)=AVAILABLE, EventSeat exists=False`.
  Selecting such a seat lets the user click Hold, which then fails with `400 One or more seats do not belong to this event.`
- **Proposed fix:** Skip seats with `es is None` (or mark them `"UNAVAILABLE"` and disable them in the UI). Add regression test.

### SF-13 — Medium: `create_hold` takes `now` before acquiring row locks
- **File:** `backend/apps/core/services.py:36-47`
- **Proof:** `now = timezone.now()` and `expiry = now + timedelta(...)` are evaluated on lines 36–37, *before* `transaction.atomic()` and `EventSeat.objects.select_for_update()`. Under lock wait, holds that expired during the wait are not reclaimed, and the new hold's TTL is shortened by wait duration. (Compare with `confirm_booking`, which correctly reads `now` after locking on line 203.)
- **Proposed fix:** Move `now = timezone.now()` and `expiry = ...` inside `with transaction.atomic():` immediately after `EventSeat` row locks are acquired (and recompute `now` after locking expired `Hold` rows if desired).

### SF-14 — Medium: `cancel_booking` allows cancelling past/started events
- **File:** `backend/apps/core/services.py:248-281`
- **Proof:** Executed proof:
  - `[9] Cancel booking for already-ended event: status=CANCELLED, changed=True`.
  Unlike `create_hold` and `confirm_booking`, `cancel_booking` does not check `booking.event.start_time <= now`.
- **Proposed fix:** Confirm product rule (block cancellation after `event.start_time <= now` with `409 event_started`, unless post-start cancellation is intentionally desired). Add regression test.

### SF-15 — Low: Frontend `Idempotency-Key` regenerated on retry & hold cleared on transient errors
- **File:** `frontend/src/App.tsx:301-331`
- **Proof:**
  - Line 307 sends `'Idempotency-Key': crypto.randomUUID()` on every click instead of keeping one key per hold.
  - Lines 325–326 call `setHold(null)` for *any* error, including network failure (`status === 0`) or `5xx`, permanently discarding the user's `hold.token` even though the hold is still active on the server.
- **Proposed fix:** Generate `idempotencyKey` once when a hold is created and store it in `HoldState`; only clear `hold` on terminal statuses (`404`, `409`, `410`), keeping it on `0`/`5xx` so the user can safely retry with the same key and token.

### SF-16 — Low: N+1 database queries in `seat_map` and `my_bookings`
- **File:** `backend/apps/core/views.py:143-145, 244-247`
- **Proof:** Executed proof with 5 zones and 5 bookings:
  - `seat_map queries (5 zones): 10` (`zone.seats.filter(is_active=True)` inside loop defeats `prefetch_related`).
  - `my_bookings queries (5 bookings): 9` (`booking.booking_seats.select_related(...).all()` inside loop defeats `prefetch_related`).
- **Proposed fix:** Filter `s.is_active` in Python over `zone.seats.all()`, and iterate `booking.booking_seats.all()` in `booking_data` (keeping `prefetch_related` in callers).

### SF-17 — Low: Missing DB constraints & `booking_reference` collision handling
- **Files:** `backend/apps/core/models.py:84-97, 125-145`, `backend/apps/core/services.py:232`
- **Proof:** Executed proofs:
  - `EventSeat negative price allowed in DB: -50.00`.
  - `Cross-event SeatClaim allowed in DB: hold.event=1, event_seat.event=2`.
  - `booking_reference = secrets.token_hex(5).upper()` (40 bits) is not retried on unique collision.
- **Proposed fix:** Add `CheckConstraint(condition=Q(price__gte=0), name="event_seat_price_non_negative")` on `EventSeat` (migration); validate event match in `SeatClaim.clean()` (or trigger/composite FK if strict DB-level cross-event integrity is wanted); keep retry loop on `booking_reference` collision (or lengthen reference within `max_length=14`).

### SF-18 — Low: Frontend lint warnings, accessibility, and UX defects
- **File:** `frontend/src/App.tsx:65-71, 89-97, 185, 198, 413, 684-717, 888-949`
- **Proof:**
  - `oxlint` reports 2 warnings: `react(set-state-in-effect)` at lines 185 and 198.
  - `dateLabel` hardcodes `timeZone: 'Asia/Kolkata'` instead of `event.venue.timezone`.
  - Seat grid ignores `seat.grid_row` / `seat.grid_column` (sparse or deactivated seats shift positions).
  - Auth modal lacks `role="dialog"`, `aria-modal="true"`, Escape handler; brand `<a>` lacks `e.preventDefault()`; login password input sets `minLength={8}`; `api()` re-fetches `GET /api/csrf/` before every mutating request even when `csrftoken` cookie is already present.
- **Proposed fix:** Clean up the 2 `oxlint` warnings, pass `event.venue.timezone` to `dateLabel`, place seats with `gridRow`/`gridColumn` CSS styles, add dialog ARIA + Escape close, skip `GET /api/csrf/` when `cookie('csrftoken')` is already non-empty (retrying once on 403), and only enforce `minLength={8}` when `auth === 'register'`.

### SF-19 — Low: CI & dependency supply-chain hardening
- **Files:** `.github/workflows/ci.yml`, `backend/requirements.txt`
- **Proof:** GitHub Actions tags (`@v4`, `@v5`, `@v2`) are mutable rather than SHA-pinned; CI runs Python `3.13` / Postgres `16` vs local Python `3.14` / Postgres `18`; `python manage.py check --deploy` is not gated; `backend/requirements.txt` uses version ranges without hashes; `gitleaks/gitleaks-action@v2` requires `GITLEAKS_LICENSE` for org repos.
- **Proposed fix:** Pin actions to commit SHAs, align CI Python/Postgres matrix or document supported versions, add `python manage.py check --deploy --fail-level WARNING` once SF-07 is resolved, and consider generating a pinned/hashed lockfile (`pip-compile --generate-hashes` or `uv.lock`).

### SF-20 — Info: 100-user contention test runs in waves of 20
- **File:** `backend/apps/core/test_postgres_concurrency.py:58-80`
- **Proof:** `ThreadPoolExecutor(max_workers=20)` with `Barrier(20)` executes 100 attempts across 5 waves of 20 concurrent connections (to avoid PostgreSQL's default `max_connections=100`). This is sensible and explicitly documented in code, so it should also be stated accurately in `README.md`.
- **Proposed fix:** Update `README.md` wording to note `max_workers=20` waves; optionally raise `max_connections` in CI Postgres service if testing 100 truly simultaneous connections is desired.

### SF-21 — Info: Outdated documentation & minor repo hygiene
- **Files:** `docs/API_DOCUMENTATION.md`, `docs/DATABASE_SCHEMA.md`, `docs/ARCHITECTURE.md`, `docs/MILESTONE_1_REPORT.md`, `README.md`, `backend/apps/`
- **Proof:** `docs/API_DOCUMENTATION.md` documents old routes (`POST /holds/release/`, `POST /bookings/confirm/`, port `8000`). `docs/DATABASE_SCHEMA.md` and `docs/ARCHITECTURE.md` describe the removed `EventSeat`-based hold schema instead of `Hold` + `SeatClaim`. `README.md` cites `14` backend / `4` frontend tests (now `17` / `7` + `1` E2E) and `5173` in `.env` example. Empty directories exist under `backend/apps/{accounts,bookings,common,events,seating,venues}` and a stale migration `.pyc` sits in `backend/apps/core/migrations/__pycache__/`.
- **Proposed fix:** Update `README.md` and `docs/` to match current routes, schema, ports, and test counts (in Phase 4 after fixes).

---

## Phase 4: Remediation Status

| ID | Severity | Commit | Status |
|---|---|---|---|
| SF-01 | High | `94a3656` | **Fixed** (TDD red → green: switched to `SimpleRateThrottle`) |
| SF-02 | High | `09706cf` | **Fixed** (TDD red → green: expanded sorted lock set releases all sibling claims, reclaims `expired` stuck claims, plus non-destructive migration `0003_release_stuck_expired_claims.py`; found **2 stuck claims** in local PostgreSQL `SeatFlow` DB — cleared once `migrate` runs on it) |
| SF-03 | Medium | `8091b12` | **Fixed** (`validate_email`, max 150 chars, `validate_password`, password length 8–128) |
| SF-04 | Medium | `7baeb48` | **Fixed** (`enforce_csrf` on anonymous `register` and `auth_login`) |
| SF-05 | Medium | `582cdf8` | **Fixed** (savepoint `IntegrityError` handling returns `409 idempotency_key_reused`) |
| SF-06 | Medium | `086ba02` | **Fixed** (JSON object check + strict `str` / positive `int` type checks) |
| SF-07 | Medium | `650ecc2` | **Fixed** (fail-closed `DEBUG=false`, strong `SECRET_KEY` and no `*` host guard, HSTS/SSL/proxy headers, `conn_health_checks=True`, default port `5174`) |
| SF-08 | Medium | `6121a43` | **Fixed** (`DRF_NUM_PROXIES=0`, optional `REDIS_URL`, split `holds_read` / `holds`, throttles on `confirm`/`release`/`cancel`) |
| SF-09 | Medium | `e91b876` | **Fixed** (`IntegrityError` on `create_user` returns `409`) |
| SF-10 | Medium | `4db0c39` | **Fixed** (`seed_demo` skips demo user when `DEBUG=false` unless opted in via `SEED_DEMO_USER=true` + `DEMO_USER_PASSWORD`) |
| SF-11 | Medium | `42635db` | **Fixed** (PostgreSQL `pg_advisory_xact_lock` per `(user, event)` enforces 6 active held seats across all holds under concurrency) |
| SF-12 | Medium | `b6d86ed` | **Fixed** (`seat_map` omits seats missing `EventSeat` inventory) |
| SF-13 | Medium | `373c38c` | **Fixed** (`create_hold` reads server `timezone.now()` after locking `EventSeat` rows) |
| SF-14 | Medium | `a9ef2f5` | **Fixed** (`cancel_booking` returns `409 event_started` when `event.start_time <= now`) |
| SF-15 | Low | `3015234` | **Fixed** (one `Idempotency-Key` per hold; keeps hold on transient errors `0`/`5xx`/`429`) |
| SF-16 | Low | `a943d08` | **Fixed** (`seat_map`: 5 queries for 5 zones; `my_bookings`: 4 queries for 4 bookings) |
| SF-17 | Low | `3036cff` | **Fixed** (`event_seat_price_non_negative` constraint migration `0004`, `SeatClaim.clean()`, `booking_reference` retry loop) |
| SF-18 | Low | `9b2ea30` | **Fixed** (`oxlint` 0 warnings, `event.venue.timezone`, `gridRow`/`gridColumn`, modal `role="dialog"` + Escape, brand `preventDefault()`, CSRF cookie reuse, login password `minLength` only on register) |
| SF-19 | Low | `a5f8817` | **Fixed** (SHA-pinned GitHub Actions with dereferenced commit SHAs + `check --deploy --fail-level WARNING` gate) |
| SF-20 | Info | `a8a5923` | **Documented** (`README.md` notes `max_workers=20` waves under PG default `max_connections=100`) |
| SF-21 | Info | `a8a5923` | **Partially fixed** (updated `README.md`, `docs/API_DOCUMENTATION.md`, `docs/ARCHITECTURE.md`, `docs/DATABASE_SCHEMA.md`; kept `docs/MILESTONE_1_REPORT.md` as historical snapshot and left untracked empty `backend/apps/*` dirs / `__pycache__` untouched) |
| SF-22 | **High** (found in Phase 4 cross-origin E2E) | `fd06efa` | **Fixed** (`idempotency-key` added to `CORS_ALLOW_HEADERS` in `backend/config/settings.py`; without it every cross-origin confirm preflight failed in browsers) |

### Phase 4 Security Scan Results

| Tool | Result |
|---|---|
| `semgrep` (`p/owasp-top-ten`, `p/django`, `p/typescript`, `SEMGREP_SEND_METRICS=off`, explicit targets `backend/apps backend/config frontend/src e2e`) | **0 findings** (`229` rules, `25` files, exit `0`) |
| `gitleaks` (`gitleaks git --redact`, `23` commits) | **0 leaks** (exit `0`) after adding `.gitleaksignore` for 1 false positive: `62ef786ced6607dc7efe03caf5515831fcabcfb6:backend/apps/core/services.py:generic-api-key:167` (`def confirm_booking(..., idempotency_key=""):`) |
| `pip-audit -r backend/requirements.txt` | **No known vulnerabilities found** (exit `0`) |
| `npm audit --audit-level=high` (`frontend/`) | **0 vulnerabilities** (exit `0`) |

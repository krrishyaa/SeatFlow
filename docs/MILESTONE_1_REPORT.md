# Milestone 1 implementation report

## Repository audit

The supplied workspace was empty: no source files, Git repository, tests, dependencies, or environment configuration were present. Python 3.13.7, Node 24.16.0, npm 11.13.0, and Git 2.54.0 were available. A PostgreSQL 18 Windows service was running. `psql.exe` exists under `C:\Program Files\PostgreSQL\18\bin` but is not on PATH; Docker was not available. A local `psql -U postgres -h localhost -w` attempt failed with `fe_sendauth: no password supplied`.

## Architecture and implementation

Created a Django REST + React TypeScript modular monolith. Backend domain code is kept in one `apps.core` Django app for this first milestone. Implemented venue/event/seat models, per-event seat inventory, database constraints, timed holds with digest-only tokens, transactional release and confirmation, hold ownership checks, expiry reclamation, idempotent confirmation, session auth, dynamic maps, demo seeding, and the discovery/booking UI. PostgreSQL is selected with `DATABASE_URL`; absent that setting, local development falls back to SQLite.

## Important files

- `backend/apps/core/models.py`, `services.py`, `views.py`, and `urls.py`
- `backend/apps/core/migrations/0001_initial.py`
- `backend/apps/core/management/commands/seed_demo.py`
- `frontend/src/App.tsx` and `frontend/src/App.css`
- `README.md` and `docs/`

## API

See `API_DOCUMENTATION.md` for methods, paths, access, and hold payloads.

## Testing evidence

### PASS

- `cd backend; python manage.py migrate` — all Django and core migrations applied to the local SQLite database.
- `cd backend; python manage.py seed_demo` — returned “Demo venues, zones, seats, events, and inventory are ready.” twice; rerun did not create duplicate demo entities.
- `cd backend; python manage.py test apps.core -v 2` — `Ran 8 tests ... OK (skipped=1)`. Seven service/API tests passed; the PostgreSQL-only concurrency test was skipped because this test run used SQLite.
- `cd backend; python manage.py check` — “System check identified no issues (0 silenced).”
- `cd backend; python manage.py makemigrations --check --dry-run` — “No changes detected.”
- `cd frontend; npm run test` — 2 tests passed (discovery and seat-map zone selection/auth gate).
- `cd frontend; npm run build` — TypeScript check and Vite production build passed.
- `cd frontend; npm run lint` — exit code 0, no diagnostics.
- Started Django with `python manage.py runserver 127.0.0.1:8000 --noreload`; GET `/api/health/` returned `{"status":"ok"}`, GET `/api/events/` returned three seeded upcoming events, and anonymous GET `/api/auth/me/` returned 403 as intended.
- Started Vite with `npm run dev -- --host 127.0.0.1`; GET `/` returned HTTP 200. The backend health endpoint returned HTTP 200 during the same smoke check.

### FAIL

- None of the executed checks failed in the final run. An initial frontend test assertion failed because it expected the venue text as a standalone text node; the assertion was corrected and the suite then passed.

### BLOCKED

- PostgreSQL migrations and concurrent hold verification. The PostgreSQL 18 service is running, but local `postgres` authentication cannot proceed without a password (`fe_sendauth: no password supplied`). I did not change the service authentication configuration. SQLite's `select_for_update()` is a no-op, so its passing service tests are not concurrency evidence.

### NOT TESTED

- Frontend browser end-to-end tests for authentication, hold countdown, conflict handling, confirmation, and booking history.
- Concurrent confirmation attempts on independent PostgreSQL connections.
- PostgreSQL migration application and runtime API against PostgreSQL.

## Known limitations

- PostgreSQL is installed and running, but credentials are unavailable in this session. SQLite does not validate row-lock serialization.
- Prices are stored as zero for the initial no-payment workflow; event-specific pricing is not implemented.
- Frontend automated component tests and PostgreSQL independent-connection concurrency tests are not yet implemented.
- UI uses a single-page view state rather than URL-addressable routing.

## Milestone status

Milestone 1 is **not fully complete**: the application is a usable SQLite-backed local workflow, but PostgreSQL migrations and required concurrency verification remain blocked. Do not treat concurrency as passed until run against PostgreSQL.

## Next milestone

Provision PostgreSQL in the development environment, run the full concurrency suite with independent connections, then add event-specific pricing and payment only as a separately approved milestone.

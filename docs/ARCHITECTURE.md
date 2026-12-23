# Architecture

SeatFlow uses a modular monolith. The API, domain models, reservation service, and local frontend are in one repository and run as two development servers.

```mermaid
flowchart LR
  Browser[React + TypeScript] -->|Session cookie + CSRF| API[Django REST API]
  API --> Auth[Django Authentication]
  API --> Domain[Venue / Event / Seating / Booking models]
  Domain --> DB[(PostgreSQL)]
  Domain --> Local[(SQLite fallback for local evaluation)]
  API --> Service[Reservation service]
  Service -->|atomic transaction + ordered row locks| DB
```

## Backend boundaries

- `config/`: settings, URL routing, and WSGI entry point.
- `apps/core/models.py`: venue, zones, seats, events, per-event inventory (`EventSeat`), `Hold`, `SeatClaim`, `Booking`, and `BookingSeat`.
- `apps/core/services.py`: hold, release, confirm, and cancel transactions. Raw hold tokens are returned once and only SHA-256 digests are stored.
- `apps/core/views.py`: strict JSON input validation, session auth with CSRF enforcement on login/register, rate limiting, and response serialization.
- `apps/core/management/commands/seed_demo.py`: safe, repeatable sample data creation (demo user seeded only when `DEBUG=true` or explicitly opted in).

## Reservation flow

Transactions use one global lock order: per-`(user, event)` PostgreSQL advisory lock in `create_hold`, then `EventSeat` rows sorted by ascending `id`, then `Hold` rows sorted by ascending `id`, then `Booking`. Requests are all-or-nothing. Reclaiming an expired hold (or any stuck claim on an already-`expired` hold) locks all sibling seats in ascending `id` order before releasing every unreleased claim of that hold. Confirm checks expiry using server time taken after locks, creates one `Booking` (unique per `Hold` and per `(user, idempotency_key)`), leaves `SeatClaim`s unreleased, and marks the hold `confirmed`. Cancelling a booking is only allowed before `event.start_time`.

The PostgreSQL row-lock and advisory-lock path is the authoritative concurrency path. SQLite's `select_for_update()` is a no-op and must not be used to claim concurrency behavior is verified.

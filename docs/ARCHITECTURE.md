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
- `apps/core/models.py`: venue, zones, seats, events, per-event inventory, bookings, and booking-seat allocation.
- `apps/core/services.py`: hold, release, and confirmation transactions. Raw hold tokens are returned once and only SHA-256 digests are stored.
- `apps/core/views.py`: API input checks, session auth, and response serialization.
- `apps/core/management/commands/seed_demo.py`: safe, repeatable sample data creation.

## Reservation flow

Hold and confirm operations lock `EventSeat` rows in `(event_id, seat_id)` order inside transactions. A request is all-or-nothing. Expired holds are reclaimed during a new hold and reported available by the seat-map endpoint. Confirm creates one booking, allocates every seat, and changes all inventory rows to `BOOKED` in one transaction. The unique event-seat allocation and per-user idempotency key are enforced in the database.

The PostgreSQL row-lock path is the authoritative concurrency path. SQLite's `select_for_update()` is a no-op and must not be used to claim the concurrency behavior is verified.

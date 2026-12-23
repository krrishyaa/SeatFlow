# Database schema

```mermaid
erDiagram
  AUTH_USER ||--o{ HOLD : owns
  AUTH_USER ||--o{ BOOKING : owns
  VENUE ||--o{ VENUE_ZONE : contains
  VENUE ||--o{ EVENT : hosts
  VENUE_ZONE ||--o{ SEAT : contains
  EVENT ||--o{ EVENT_SEAT : inventory
  SEAT ||--o{ EVENT_SEAT : offered_as
  EVENT ||--o{ HOLD : holds_for
  HOLD ||--|{ SEAT_CLAIM : claims
  EVENT_SEAT ||--o{ SEAT_CLAIM : claimed_by
  HOLD ||--o| BOOKING : confirms_to
  EVENT ||--o{ BOOKING : booked_for
  BOOKING ||--|{ BOOKING_SEAT : includes
  EVENT_SEAT ||--o{ BOOKING_SEAT : allocated_to
```

- `EventSeat` enforces unique `(event, seat)` and `price >= 0` (`event_seat_price_non_negative`).
- `Hold` stores only the SHA-256 `token_digest`, `expires_at`, and `status` (`active`, `confirmed`, `cancelled`, `expired`).
- `SeatClaim` enforces the PostgreSQL partial unique constraint `one_live_claim_per_seat` on `(event_seat)` where `released_at IS NULL`, plus model `clean()` validation that `event_seat.event_id == hold.event_id`.
- `Booking` has a `OneToOneField` to `Hold`, a unique `booking_reference`, and a partial unique constraint `unique_booking_idempotency_per_user` on `(user, idempotency_key)` where `idempotency_key > ''`.
- `BookingSeat.event_seat` is a `ForeignKey` (`PROTECT`), allowing seats from cancelled bookings to be rebooked while keeping historical booking lines intact.
- Seat row labels and grid cells are unique within a zone; zone names are unique within their venue.

Migrations live in `backend/apps/core/migrations/`: `0001_initial.py`, `0002_alter_booking_status_alter_bookingseat_event_seat.py`, `0003_release_stuck_expired_claims.py`, and `0004_eventseat_event_seat_price_non_negative.py`.

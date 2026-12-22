# Database schema

```mermaid
erDiagram
  AUTH_USER ||--o{ EVENT_SEAT : holds
  AUTH_USER ||--o{ BOOKING : owns
  VENUE ||--o{ VENUE_ZONE : contains
  VENUE ||--o{ EVENT : hosts
  VENUE_ZONE ||--o{ SEAT : contains
  EVENT ||--o{ EVENT_SEAT : inventory
  SEAT ||--o{ EVENT_SEAT : offered_as
  EVENT ||--o{ BOOKING : booked_for
  BOOKING ||--|{ BOOKING_SEAT : includes
  EVENT_SEAT ||--o| BOOKING_SEAT : allocated_to
```

`EventSeat` is the authoritative per-event seat resource. Its unique `(event, seat)` constraint prevents duplicate inventory. State checks require an owner and deadline while held, and clear the owner when available/booked. Indexes support event status and expiry queries. `BookingSeat.event_seat` is one-to-one, so an inventory row cannot be allocated twice. Seat row labels and grid cells are unique within a zone. Zone names are unique in their venue, event slug and booking reference are unique, and booking idempotency is unique per user.

The Django built-in user model is used. `PROTECT` prevents deletion of venues/events/seats once booking history references them; zones cascade to unallocated seats. The initial schema is in `backend/apps/core/migrations/0001_initial.py`.

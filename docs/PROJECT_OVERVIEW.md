# SeatFlow project overview

SeatFlow is a locally runnable venue reservation application. Its core purpose is to maintain one authoritative reservation state per physical seat and event. A customer can browse events, inspect a dynamic seat map, place a temporary hold, then confirm the hold into a booking.

## Current implementation

- Django REST Framework backend with Django session authentication and CSRF protection.
- React + TypeScript + Vite frontend with responsive event discovery, authentication, seat map, hold countdown, confirmation, and booking history screens.
- PostgreSQL via `DATABASE_URL`; SQLite fallback supports local evaluation where PostgreSQL is unavailable.
- Reservation operations live in `apps.core.services`; availability is derived from EventSeat state and the hold deadline.

## Milestone assessment

The application code and SQLite workflow are implemented. PostgreSQL migrations are configured but have not been exercised in this environment. Concurrent transaction verification requires PostgreSQL and remains blocked until a PostgreSQL service is available.

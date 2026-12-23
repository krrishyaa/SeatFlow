# API documentation

Base URL: `http://127.0.0.1:8001/api/` (proxied from the Vite dev/preview server at `http://127.0.0.1:5174/api/`). JSON request bodies must be JSON objects. All mutating requests — including `POST /auth/register/` and `POST /auth/login/` — require the Django `csrftoken` cookie (obtained via `GET /csrf/`) and matching `X-CSRFToken` header.

| Method | Path | Access | Purpose |
|---|---|---|---|
| GET | `/health/` | Public | Health status |
| GET | `/csrf/` | Public | Set CSRF cookie |
| POST | `/auth/register/` | Public (CSRF + rate limited) | Create account (`name`, `email`, `password`) |
| POST | `/auth/login/` | Public (CSRF + rate limited) | Start session (`email`, `password`) |
| POST | `/auth/logout/` | Signed in | End session |
| GET | `/auth/me/` | Signed in | Current account |
| GET | `/events/` | Public | Upcoming open events with venue |
| GET | `/events/{id}/` | Public | Event details |
| GET | `/events/{id}/seats/` | Public | Zones, seat coordinates, and authoritative availability (omits seats without `EventSeat` inventory; never exposes holder identity) |
| GET | `/holds/` | Signed in (rate limited: `holds_read`) | List current user's active unexpired holds |
| POST | `/holds/` | Signed in (rate limited: `holds`) | Hold seats (`event_id`, `seat_ids`); max 6 active held seats per user per event across all holds |
| POST | `/holds/{id}/confirm/` | Signed in (rate limited: `holds`) | Confirm own hold (`hold_token`; optional `Idempotency-Key` header) |
| DELETE | `/holds/{id}/` | Signed in (rate limited: `holds`) | Release own unconfirmed hold |
| GET | `/bookings/` | Signed in | Current user's booking history |
| POST | `/bookings/{id}/cancel/` | Signed in (rate limited: `holds`) | Cancel own booking before the event starts (`409` after start) |

Example hold body:

```json
{"event_id": 1, "seat_ids": [12, 13]}
```

The hold response contains `hold_id`, `hold_token`, `expires_at`, `seat_ids`, and `status`. Keep the token client-side only; only its SHA-256 digest is stored on the server. Confirmation returns a reference, event information, and seat labels. Conflicts respond with HTTP `409` (and expired confirms with `410`) plus a short `detail` and machine-readable `code`. Other users' holds and bookings return `404`.

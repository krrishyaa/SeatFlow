# API documentation

Base URL: `http://127.0.0.1:8000/api/`. JSON request bodies are used. Session-authenticated writes require the Django `csrftoken` cookie and matching `X-CSRFToken` header. Registration/login establish a session.

| Method | Path | Access | Purpose |
|---|---|---|---|
| GET | `/health/` | Public | Health status |
| GET | `/csrf/` | Public | Set CSRF cookie |
| POST | `/auth/register/` | Public | Create account (`name`, `email`, `password`) |
| POST | `/auth/login/` | Public | Start session (`email`, `password`) |
| POST | `/auth/logout/` | Signed in | End session |
| GET | `/auth/me/` | Signed in | Current account |
| GET | `/events/` | Public | Upcoming open events with venue |
| GET | `/events/{id}/` | Public | Event details |
| GET | `/events/{id}/seats/` | Public | Zones, seat coordinates, and authoritative availability |
| POST | `/holds/` | Signed in | Hold seats (`event_id`, `seat_ids`) |
| POST | `/holds/release/` | Signed in | Release own hold (`hold_token`) |
| POST | `/bookings/confirm/` | Signed in | Confirm own hold (`hold_token`; `Idempotency-Key` header) |
| GET | `/bookings/` | Signed in | Current user's booking history |

Example hold body:

```json
{"event_id": 1, "seat_ids": [12, 13]}
```

The hold response contains `hold_token`, `expires_at`, and the seat IDs. Keep the token client-side only; it is never persisted in plaintext. Confirmation returns a reference, event information, and seat labels. A conflict responds with HTTP 409 and a short `detail` plus machine-readable `code`.

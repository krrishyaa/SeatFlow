import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from .models import Booking, BookingSeat, Event, EventSeat, Hold, SeatClaim


class ReservationError(Exception):
    def __init__(self, message, code="conflict", status_code=409):
        self.code = code
        self.status_code = status_code
        super().__init__(message)


class _RetryWithExpandedLocks(Exception):
    def __init__(self, lock_ids):
        self.lock_ids = lock_ids


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_hold(*, user, event_id, seat_ids):
    if type(event_id) is not int or event_id <= 0:
        raise ReservationError("event_id must be a positive integer.", "invalid_event", status_code=400)
    if not isinstance(seat_ids, (list, tuple)) or not all(type(value) is int and value > 0 for value in seat_ids):
        raise ReservationError("seat_ids must be a list of positive integers.", "invalid_seats", status_code=400)
    ids = sorted(set(seat_ids))
    if not ids or len(ids) != len(seat_ids):
        raise ReservationError("Choose one or more distinct seats.", "invalid_seats", status_code=400)
    max_seats = getattr(settings, "MAX_SEATS_PER_HOLD", 6)
    if len(ids) > max_seats:
        raise ReservationError(f"You can hold at most {max_seats} seats at a time.", "too_many_seats", status_code=400)

    token = secrets.token_urlsafe(32)
    lock_event_seat_ids = None
    expiry = None

    try:
        for _attempt in range(3):
            try:
                with transaction.atomic():
                    # Global lock order: advisory(user, event) -> EventSeats by id -> Hold by id -> Booking.
                    # Serializes concurrent holds from the same user on disjoint seats of the same event.
                    if connection.vendor == "postgresql":
                        with connection.cursor() as cursor:
                            cursor.execute(
                                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                                [f"seatflow:hold:{user.pk}:{event_id}"],
                            )
                    if lock_event_seat_ids is None:
                        locked_rows = list(
                            EventSeat.objects.select_for_update()
                            .filter(event_id=event_id, seat_id__in=ids)
                            .select_related("seat__zone")
                            .order_by("id")
                        )
                        rows = locked_rows
                    else:
                        locked_rows = list(
                            EventSeat.objects.select_for_update()
                            .filter(id__in=lock_event_seat_ids)
                            .select_related("seat__zone")
                            .order_by("id")
                        )
                        rows = [row for row in locked_rows if row.event_id == event_id and row.seat_id in ids]

                    if len(rows) != len(ids):
                        raise ReservationError(
                            "One or more seats do not belong to this event.",
                            "invalid_seats",
                            status_code=400,
                        )

                    # Read server time AFTER acquiring seat row locks so lock wait cannot shorten TTL or miss expiry.
                    now = timezone.now()
                    expiry = now + timedelta(seconds=settings.SEAT_HOLD_SECONDS)

                    event = Event.objects.filter(pk=event_id).first()
                    if not event or event.booking_status != Event.BookingStatus.OPEN or event.start_time <= now:
                        raise ReservationError(
                            "This event is not accepting reservations.",
                            "event_closed",
                            status_code=409,
                        )

                    for row in rows:
                        if row.seat.zone.venue_id != event.venue_id or not row.seat.is_active:
                            raise ReservationError(
                                "One or more seats are not bookable.",
                                "invalid_seats",
                                status_code=400,
                            )

                    event_seat_ids = [row.id for row in rows]
                    locked_id_set = {row.id for row in locked_rows}
                    live_claims = list(
                        SeatClaim.objects.filter(event_seat_id__in=event_seat_ids, released_at__isnull=True)
                        .select_related("hold")
                        .order_by("hold_id", "id")
                    )

                    # Reclaim both expired active holds and any pre-existing stuck claims on expired holds.
                    expired_hold_ids = sorted(
                        {
                            claim.hold_id
                            for claim in live_claims
                            if claim.hold.status == Hold.Status.EXPIRED
                            or (claim.hold.status == Hold.Status.ACTIVE and claim.hold.expires_at <= now)
                        }
                    )
                    if expired_hold_ids:
                        sibling_seat_ids = set(
                            SeatClaim.objects.filter(hold_id__in=expired_hold_ids, released_at__isnull=True)
                            .values_list("event_seat_id", flat=True)
                        )
                        if not sibling_seat_ids.issubset(locked_id_set):
                            raise _RetryWithExpandedLocks(sorted(locked_id_set | sibling_seat_ids))

                        locked_expired = list(
                            Hold.objects.select_for_update()
                            .filter(id__in=expired_hold_ids)
                            .filter(
                                Q(status=Hold.Status.EXPIRED)
                                | Q(status=Hold.Status.ACTIVE, expires_at__lte=now)
                            )
                            .order_by("id")
                        )
                        locked_expired_ids = [h.id for h in locked_expired]
                        if locked_expired_ids:
                            # Release ALL claims of each expired hold so no sibling seat is left stuck.
                            SeatClaim.objects.filter(
                                hold_id__in=locked_expired_ids,
                                released_at__isnull=True,
                            ).update(released_at=now)
                            Hold.objects.filter(id__in=locked_expired_ids, status=Hold.Status.ACTIVE).update(
                                status=Hold.Status.EXPIRED,
                                updated_at=now,
                            )

                    remaining_live = SeatClaim.objects.filter(
                        event_seat_id__in=event_seat_ids,
                        released_at__isnull=True,
                    ).exists()
                    if remaining_live:
                        raise ReservationError(
                            "At least one selected seat was just taken. Please pick another seat.",
                            "conflict",
                            status_code=409,
                        )

                    active_held_count = SeatClaim.objects.filter(
                        hold__user=user,
                        hold__event_id=event_id,
                        hold__status=Hold.Status.ACTIVE,
                        hold__expires_at__gt=now,
                        released_at__isnull=True,
                    ).count()
                    if active_held_count + len(ids) > max_seats:
                        raise ReservationError(
                            f"You can hold at most {max_seats} active seats per event.",
                            "too_many_seats",
                            status_code=400,
                        )

                    hold = Hold.objects.create(
                        user=user,
                        event=event,
                        token_digest=digest_token(token),
                        expires_at=expiry,
                        status=Hold.Status.ACTIVE,
                    )
                    SeatClaim.objects.bulk_create([SeatClaim(event_seat=row, hold=hold) for row in rows])
                    break
            except _RetryWithExpandedLocks as retry:
                lock_event_seat_ids = retry.lock_ids
        else:
            raise ReservationError(
                "At least one selected seat was just taken. Please pick another seat.",
                "conflict",
                status_code=409,
            )
    except IntegrityError as exc:
        raise ReservationError(
            "At least one selected seat was just taken. Please pick another seat.",
            "conflict",
            status_code=409,
        ) from exc

    return {
        "hold_id": hold.pk,
        "hold_token": token,
        "expires_at": expiry,
        "seat_ids": ids,
        "status": hold.status,
    }


def release_hold(*, user, hold_id):
    hold_ref = Hold.objects.filter(pk=hold_id, user=user).first()
    if not hold_ref:
        raise ReservationError("Hold not found.", "not_found", status_code=404)

    event_seat_ids = sorted(
        set(SeatClaim.objects.filter(hold_id=hold_ref.pk).values_list("event_seat_id", flat=True))
    )

    with transaction.atomic():
        # Strict lock order: EventSeats sorted by id FIRST, then Hold.
        if event_seat_ids:
            list(EventSeat.objects.select_for_update().filter(id__in=event_seat_ids).order_by("id"))
        hold = Hold.objects.select_for_update().filter(pk=hold_id, user=user).first()
        if not hold:
            raise ReservationError("Hold not found.", "not_found", status_code=404)
        if hold.status == Hold.Status.CONFIRMED:
            raise ReservationError("A confirmed booking cannot be released.", "already_confirmed", status_code=409)

        now = timezone.now()
        released = SeatClaim.objects.filter(hold=hold, released_at__isnull=True).update(released_at=now)
        if hold.status == Hold.Status.ACTIVE:
            hold.status = Hold.Status.EXPIRED if hold.expires_at <= now else Hold.Status.CANCELLED
            hold.save(update_fields=["status", "updated_at"])

    return released


def confirm_booking(*, user, hold_id, token, idempotency_key=""):
    if idempotency_key and len(idempotency_key) > 128:
        raise ReservationError("Invalid Idempotency-Key.", "invalid_idempotency_key", status_code=400)

    # 1. Find the hold for this user and note its seats (404 reveals nothing about other users).
    hold_ref = Hold.objects.filter(pk=hold_id, user=user).first()
    if not hold_ref:
        raise ReservationError("Hold not found.", "not_found", status_code=404)

    event_seat_ids = sorted(
        set(SeatClaim.objects.filter(hold_id=hold_ref.pk).values_list("event_seat_id", flat=True))
    )

    outcome_error = None
    booking = None
    created = False

    with transaction.atomic():
        # 2. Strict lock order: EventSeats sorted by id FIRST, then Hold.
        locked_seats = list(
            EventSeat.objects.select_for_update()
            .filter(id__in=event_seat_ids)
            .order_by("id")
        )
        hold = Hold.objects.select_for_update().select_related("event").filter(pk=hold_id, user=user).first()
        if not hold:
            outcome_error = ReservationError("Hold not found.", "not_found", status_code=404)
        # 3. Constant-time token digest comparison.
        elif not token or not hmac.compare_digest(hold.token_digest, digest_token(token)):
            outcome_error = ReservationError("Invalid hold token.", "invalid_token", status_code=400)
        # 4. Safe retry: if already confirmed, return the existing booking.
        elif hold.status == Hold.Status.CONFIRMED:
            booking = Booking.objects.get(hold=hold)
            created = False
        else:
            # 5. Reject if cancelled or expired, using server time taken AFTER locks.
            now = timezone.now()
            if hold.status == Hold.Status.CANCELLED:
                outcome_error = ReservationError(
                    "This hold was cancelled.",
                    "hold_cancelled",
                    status_code=409,
                )
            elif hold.status == Hold.Status.EXPIRED or hold.expires_at <= now:
                if hold.status == Hold.Status.ACTIVE:
                    SeatClaim.objects.filter(hold=hold, released_at__isnull=True).update(released_at=now)
                    hold.status = Hold.Status.EXPIRED
                    hold.save(update_fields=["status", "updated_at"])
                outcome_error = ReservationError(
                    "Your hold has expired. Please select seats again.",
                    "hold_expired",
                    status_code=410,
                )
            elif hold.event.booking_status != Event.BookingStatus.OPEN or hold.event.start_time <= now:
                outcome_error = ReservationError(
                    "This event is not accepting reservations.",
                    "event_closed",
                    status_code=409,
                )
            else:
                # 6. Create booking and mark hold confirmed; claims stay unreleased.
                for ref_attempt in range(3):
                    try:
                        with transaction.atomic():
                            booking = Booking.objects.create(
                                user=user,
                                event=hold.event,
                                hold=hold,
                                booking_reference=secrets.token_hex(5).upper(),
                                idempotency_key=idempotency_key,
                                confirmed_at=now,
                            )
                            BookingSeat.objects.bulk_create(
                                [BookingSeat(booking=booking, event_seat=row, price_at_booking=row.price) for row in locked_seats]
                            )
                            hold.status = Hold.Status.CONFIRMED
                            hold.save(update_fields=["status", "updated_at"])
                            created = True
                        break
                    except IntegrityError as exc:
                        if (
                            idempotency_key
                            and Booking.objects.filter(user=user, idempotency_key=idempotency_key)
                            .exclude(hold=hold)
                            .exists()
                        ):
                            outcome_error = ReservationError(
                                "This Idempotency-Key was already used for a different reservation.",
                                "idempotency_key_reused",
                                status_code=409,
                            )
                            break
                        if "booking_reference" in str(exc) and ref_attempt < 2:
                            continue
                        raise

    if outcome_error is not None:
        raise outcome_error
    return booking, created


def cancel_booking(*, user, booking_id):
    # Find the booking for this user first (404 reveals nothing about other users).
    booking_ref = Booking.objects.filter(pk=booking_id, user=user).first()
    if not booking_ref:
        raise ReservationError("Booking not found.", "not_found", status_code=404)

    event_seat_ids = sorted(
        set(SeatClaim.objects.filter(hold_id=booking_ref.hold_id).values_list("event_seat_id", flat=True))
    )

    with transaction.atomic():
        # Strict lock order: EventSeats sorted by id FIRST, then Hold, then Booking.
        if event_seat_ids:
            list(EventSeat.objects.select_for_update().filter(id__in=event_seat_ids).order_by("id"))
        hold = Hold.objects.select_for_update().filter(pk=booking_ref.hold_id, user=user).first()
        booking = (
            Booking.objects.select_for_update()
            .select_related("event__venue")
            .filter(pk=booking_id, user=user)
            .first()
        )
        if not booking or not hold:
            raise ReservationError("Booking not found.", "not_found", status_code=404)
        if booking.status == Booking.Status.CANCELLED:
            return booking, False

        now = timezone.now()
        if booking.event.start_time <= now:
            raise ReservationError(
                "A booking cannot be cancelled after the event has started.",
                "event_started",
                status_code=409,
            )
        booking.status = Booking.Status.CANCELLED
        booking.save(update_fields=["status"])
        hold.status = Hold.Status.CANCELLED
        hold.save(update_fields=["status", "updated_at"])
        SeatClaim.objects.filter(hold=hold, released_at__isnull=True).update(released_at=now)

    return booking, True

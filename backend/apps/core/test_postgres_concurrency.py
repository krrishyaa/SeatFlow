from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
import time

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from .models import Booking, Event, EventSeat, Hold, Seat, SeatClaim, Venue, VenueZone
from .services import ReservationError, confirm_booking, create_hold

User = get_user_model()


class PostgreSQLHoldConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def _setup_event(self, seat_count=2):
        venue = Venue.objects.create(name="Concurrency Hall", slug="concurrency-hall", address="Somewhere")
        zone = VenueZone.objects.create(venue=venue, name="Floor")
        seats = [
            Seat.objects.create(
                zone=zone,
                row_label="A",
                seat_number=i,
                display_label=f"A{i}",
                grid_row=1,
                grid_column=i,
            )
            for i in range(1, seat_count + 1)
        ]
        event = Event.objects.create(
            venue=venue,
            title="Concurrency Show",
            start_time=timezone.now() + timedelta(days=1),
            end_time=timezone.now() + timedelta(days=1, hours=2),
        )
        inventory = [EventSeat.objects.create(event=event, seat=s, price=Decimal("1000.00")) for s in seats]
        return event, seats, inventory

    @skipUnlessDBFeature("has_select_for_update")
    def test_100_users_request_one_seat(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks are required")

        event, seats, inventory = self._setup_event(seat_count=1)
        users = [
            User.objects.create_user(
                username=f"race-{i}@example.test",
                email=f"race-{i}@example.test",
                password="test-password-123",
            )
            for i in range(100)
        ]
        barrier = Barrier(20)

        # Launch 100 attempts in parallel pool (max_workers=20 so we don't exhaust Postgres default max_connections=100).
        def attempt(user_id):
            close_old_connections()
            try:
                user = User.objects.get(pk=user_id)
                try:
                    barrier.wait(timeout=15)
                except Exception:
                    pass
                try:
                    create_hold(user=user, event_id=event.pk, seat_ids=[seats[0].pk])
                    return "held"
                except ReservationError as exc:
                    return f"conflict:{exc.status_code}"
            finally:
                connection.close()

        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=20) as pool:
            outcomes = list(pool.map(attempt, [u.pk for u in users]))
        elapsed = time.perf_counter() - start

        held_count = outcomes.count("held")
        conflict_count = sum(1 for o in outcomes if o == "conflict:409")
        live_claims = SeatClaim.objects.filter(event_seat=inventory[0], released_at__isnull=True).count()
        print(f"\n[bench] 100 users / 1 seat: held={held_count}, conflicts={conflict_count}, live_claims={live_claims}, elapsed={elapsed:.3f}s")

        self.assertEqual(held_count, 1)
        self.assertEqual(conflict_count, 99)
        self.assertEqual(live_claims, 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_overlapping_multiseat_requests_in_reverse_order_no_deadlock(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks are required")

        event, seats, inventory = self._setup_event(seat_count=2)
        user_a = User.objects.create_user(username="a@example.test", email="a@example.test", password="pw-password-123")
        user_b = User.objects.create_user(username="b@example.test", email="b@example.test", password="pw-password-123")
        barrier = Barrier(2)

        def attempt(args):
            user_id, seat_order = args
            close_old_connections()
            try:
                user = User.objects.get(pk=user_id)
                barrier.wait(timeout=10)
                try:
                    create_hold(user=user, event_id=event.pk, seat_ids=seat_order)
                    return "held"
                except ReservationError:
                    return "conflict"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(
                    attempt,
                    [
                        (user_a.pk, [seats[0].pk, seats[1].pk]),
                        (user_b.pk, [seats[1].pk, seats[0].pk]),
                    ],
                )
            )

        self.assertCountEqual(outcomes, ["held", "conflict"])
        # No partial hold: exactly 2 live claims belonging to the single winning hold.
        live_claims = list(SeatClaim.objects.filter(released_at__isnull=True))
        self.assertEqual(len(live_claims), 2)
        self.assertEqual(len({c.hold_id for c in live_claims}), 1)
        self.assertEqual(Hold.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_same_confirmation_sent_concurrently_creates_one_booking(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks are required")

        event, seats, _ = self._setup_event(seat_count=1)
        user = User.objects.create_user(username="retry@example.test", email="retry@example.test", password="pw-password-123")
        hold_data = create_hold(user=user, event_id=event.pk, seat_ids=[seats[0].pk])
        barrier = Barrier(5)

        def attempt(_):
            close_old_connections()
            try:
                u = User.objects.get(pk=user.pk)
                barrier.wait(timeout=10)
                booking, _ = confirm_booking(
                    user=u,
                    hold_id=hold_data["hold_id"],
                    token=hold_data["hold_token"],
                    idempotency_key="same-key",
                )
                return str(booking.pk)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=5) as pool:
            booking_ids = list(pool.map(attempt, range(5)))

        self.assertEqual(len(set(booking_ids)), 1)
        self.assertEqual(Booking.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_overlapping_3seat_reverse_and_partial_overlap_repeated(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks are required")

        user_a = User.objects.create_user(username="ov-a@example.test", email="ov-a@example.test", password="pw-password-123")
        user_b = User.objects.create_user(username="ov-b@example.test", email="ov-b@example.test", password="pw-password-123")
        event, seats, _ = self._setup_event(seat_count=3)

        cases = [
            ([seats[0].pk, seats[1].pk, seats[2].pk], [seats[2].pk, seats[1].pk, seats[0].pk], 3),
            ([seats[0].pk, seats[1].pk], [seats[2].pk, seats[1].pk], 2),
        ]
        for round_idx in range(5):
            order_a, order_b, expected_claims = cases[round_idx % len(cases)]
            Hold.objects.all().delete()
            barrier = Barrier(2)

            def attempt(args):
                user_id, seat_order = args
                close_old_connections()
                try:
                    user = User.objects.get(pk=user_id)
                    barrier.wait(timeout=10)
                    try:
                        create_hold(user=user, event_id=event.pk, seat_ids=seat_order)
                        return "held"
                    except ReservationError:
                        return "conflict"
                finally:
                    connection.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(attempt, [(user_a.pk, order_a), (user_b.pk, order_b)]))

            self.assertCountEqual(outcomes, ["held", "conflict"])
            live_claims = list(SeatClaim.objects.filter(released_at__isnull=True))
            self.assertEqual(len(live_claims), expected_claims)
            self.assertEqual(len({c.hold_id for c in live_claims}), 1)
            self.assertEqual(Hold.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_holds_by_same_user_enforce_six_seat_cap(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL advisory locks are required")

        user = User.objects.create_user(username="cap@example.test", email="cap@example.test", password="pw-password-123")
        event, seats, _ = self._setup_event(seat_count=8)
        create_hold(user=user, event_id=event.pk, seat_ids=[s.pk for s in seats[:4]])
        barrier = Barrier(2)

        def attempt(seat_ids):
            close_old_connections()
            try:
                u = User.objects.get(pk=user.pk)
                barrier.wait(timeout=10)
                try:
                    create_hold(user=u, event_id=event.pk, seat_ids=seat_ids)
                    return "held"
                except ReservationError as exc:
                    return f"err:{exc.status_code}:{exc.code}"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(
                    attempt,
                    [
                        [seats[4].pk, seats[5].pk],
                        [seats[6].pk, seats[7].pk],
                    ],
                )
            )

        self.assertCountEqual(outcomes, ["held", "err:400:too_many_seats"])
        active_claims = SeatClaim.objects.filter(
            hold__user=user,
            hold__event=event,
            hold__status=Hold.Status.ACTIVE,
            released_at__isnull=True,
        ).count()
        self.assertEqual(active_claims, 6)

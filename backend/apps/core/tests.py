from datetime import timedelta
from decimal import Decimal
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Booking, Event, EventSeat, Hold, Seat, SeatClaim, Venue, VenueZone
from .services import ReservationError, confirm_booking, create_hold, release_hold

User = get_user_model()


class ReservationServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="one@example.test", email="one@example.test", password="test-password-123"
        )
        self.other = User.objects.create_user(
            username="two@example.test", email="two@example.test", password="test-password-123"
        )
        self.venue = Venue.objects.create(name="Hall", slug="hall", address="Somewhere")
        self.zone = VenueZone.objects.create(venue=self.venue, name="Floor")
        self.seats = [
            Seat.objects.create(
                zone=self.zone,
                row_label="A",
                seat_number=i,
                display_label=f"A{i}",
                grid_row=1,
                grid_column=i,
            )
            for i in range(1, 9)
        ]
        self.event = Event.objects.create(
            venue=self.venue,
            title="Show",
            start_time=timezone.now() + timedelta(days=2),
            end_time=timezone.now() + timedelta(days=2, hours=2),
        )
        self.inventory = [
            EventSeat.objects.create(event=self.event, seat=seat, price=Decimal("500.00"))
            for seat in self.seats
        ]

    @override_settings(SEAT_HOLD_SECONDS=300)
    def test_multi_seat_hold_and_atomic_confirm_and_idempotent_retry(self):
        hold_data = create_hold(
            user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk, self.seats[1].pk]
        )
        hold = Hold.objects.get(pk=hold_data["hold_id"])
        self.assertEqual(hold.status, Hold.Status.ACTIVE)
        self.assertNotEqual(hold.token_digest, hold_data["hold_token"])
        self.assertEqual(SeatClaim.objects.filter(hold=hold, released_at__isnull=True).count(), 2)

        booking, created = confirm_booking(
            user=self.user,
            hold_id=hold.pk,
            token=hold_data["hold_token"],
            idempotency_key="confirm-one",
        )
        self.assertTrue(created)
        self.assertEqual(booking.booking_seats.count(), 2)
        self.assertEqual(Booking.objects.filter(hold=hold).count(), 1)
        hold.refresh_from_db()
        self.assertEqual(hold.status, Hold.Status.CONFIRMED)
        # Claims remain unreleased after booking confirmation.
        self.assertEqual(SeatClaim.objects.filter(hold=hold, released_at__isnull=True).count(), 2)

        # Safe retry returns the exact same booking.
        retry_booking, retry_created = confirm_booking(
            user=self.user,
            hold_id=hold.pk,
            token=hold_data["hold_token"],
            idempotency_key="confirm-one",
        )
        self.assertFalse(retry_created)
        self.assertEqual(retry_booking.pk, booking.pk)
        self.assertEqual(Booking.objects.count(), 1)

        with self.assertRaises(ReservationError) as ctx:
            create_hold(user=self.other, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        self.assertEqual(ctx.exception.status_code, 409)

    def test_max_six_seats_per_hold(self):
        with self.assertRaises(ReservationError) as ctx:
            create_hold(user=self.user, event_id=self.event.pk, seat_ids=[s.pk for s in self.seats[:7]])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(Hold.objects.count(), 0)

    def test_active_hold_cap_across_multiple_holds(self):
        first = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[s.pk for s in self.seats[:4]])
        with self.assertRaises(ReservationError) as ctx:
            create_hold(user=self.user, event_id=self.event.pk, seat_ids=[s.pk for s in self.seats[4:7]])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.code, "too_many_seats")

        create_hold(user=self.user, event_id=self.event.pk, seat_ids=[s.pk for s in self.seats[4:6]])
        with self.assertRaises(ReservationError) as ctx2:
            create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[6].pk])
        self.assertEqual(ctx2.exception.status_code, 400)

        # Expired hold owned by the same user no longer counts toward the cap.
        Hold.objects.filter(pk=first["hold_id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[6].pk, self.seats[7].pk])

    def test_multiseat_conflict_does_not_partially_hold(self):
        create_hold(user=self.other, event_id=self.event.pk, seat_ids=[self.seats[1].pk])
        with self.assertRaises(ReservationError) as ctx:
            create_hold(
                user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk, self.seats[1].pk]
            )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(Hold.objects.filter(user=self.user).count(), 0)
        self.assertEqual(SeatClaim.objects.filter(released_at__isnull=True).count(), 1)

    def test_expired_hold_is_reclaimed(self):
        old = create_hold(user=self.other, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        Hold.objects.filter(pk=old["hold_id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        fresh = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        self.assertNotEqual(old["hold_token"], fresh["hold_token"])
        self.assertEqual(Hold.objects.get(pk=old["hold_id"]).status, Hold.Status.EXPIRED)
        live = SeatClaim.objects.filter(event_seat=self.inventory[0], released_at__isnull=True).get()
        self.assertEqual(live.hold_id, fresh["hold_id"])

    def test_partial_expiry_releases_all_sibling_claims(self):
        old = create_hold(
            user=self.other, event_id=self.event.pk, seat_ids=[self.seats[0].pk, self.seats[1].pk]
        )
        Hold.objects.filter(pk=old["hold_id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])

        self.assertEqual(Hold.objects.get(pk=old["hold_id"]).status, Hold.Status.EXPIRED)
        self.assertEqual(
            SeatClaim.objects.filter(hold_id=old["hold_id"], released_at__isnull=True).count(),
            0,
        )
        reclaimed = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[1].pk])
        self.assertEqual(reclaimed["seat_ids"], [self.seats[1].pk])

    def test_create_hold_reads_server_time_after_locking(self):
        old = create_hold(user=self.other, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        t_after_lock = timezone.now() + timedelta(seconds=10)
        Hold.objects.filter(pk=old["hold_id"]).update(expires_at=t_after_lock - timedelta(seconds=1))
        calls = []
        orig_sfu = EventSeat.objects.select_for_update

        def tracked_sfu(*args, **kwargs):
            calls.append("lock")
            return orig_sfu(*args, **kwargs)

        def tracked_now():
            calls.append("now")
            return t_after_lock

        with (
            patch.object(EventSeat.objects, "select_for_update", side_effect=tracked_sfu),
            patch("apps.core.services.timezone.now", side_effect=tracked_now),
        ):
            fresh = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        self.assertEqual(calls[:2], ["lock", "now"])
        self.assertEqual(fresh["expires_at"], t_after_lock + timedelta(seconds=300))

    def test_already_stuck_expired_hold_claim_is_reclaimed(self):
        stuck_hold = Hold.objects.create(
            user=self.other,
            event=self.event,
            token_digest="c" * 64,
            expires_at=timezone.now() - timedelta(minutes=5),
            status=Hold.Status.EXPIRED,
        )
        stuck_claim = SeatClaim.objects.create(event_seat=self.inventory[2], hold=stuck_hold)

        fresh = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[2].pk])
        stuck_claim.refresh_from_db()
        self.assertIsNotNone(stuck_claim.released_at)
        live = SeatClaim.objects.filter(event_seat=self.inventory[2], released_at__isnull=True).get()
        self.assertEqual(live.hold_id, fresh["hold_id"])

    def test_confirm_after_expiry_or_wrong_token_rejected_with_no_booking(self):
        hold_data = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        # Wrong token
        with self.assertRaises(ReservationError) as ctx_tok:
            confirm_booking(user=self.user, hold_id=hold_data["hold_id"], token="wrong-token")
        self.assertEqual(ctx_tok.exception.status_code, 400)
        self.assertEqual(Booking.objects.count(), 0)

        # Expired hold
        Hold.objects.filter(pk=hold_data["hold_id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post(
            f"/api/holds/{hold_data['hold_id']}/confirm/",
            {"hold_token": hold_data["hold_token"]},
            format="json",
        )
        self.assertEqual(resp.status_code, 410)
        self.assertEqual(Booking.objects.count(), 0)
        self.assertEqual(Hold.objects.get(pk=hold_data["hold_id"]).status, Hold.Status.EXPIRED)
        self.assertEqual(SeatClaim.objects.filter(hold_id=hold_data["hold_id"], released_at__isnull=True).count(), 0)

    def test_another_user_cannot_confirm_or_release_hold_returns_404(self):
        hold_data = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        other_client = APIClient()
        other_client.force_authenticate(self.other)

        resp_confirm = other_client.post(
            f"/api/holds/{hold_data['hold_id']}/confirm/",
            {"hold_token": hold_data["hold_token"]},
            format="json",
        )
        self.assertEqual(resp_confirm.status_code, 404)

        resp_delete = other_client.delete(f"/api/holds/{hold_data['hold_id']}/")
        self.assertEqual(resp_delete.status_code, 404)
        self.assertEqual(Booking.objects.count(), 0)

    def test_hold_owner_can_release(self):
        hold_data = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        client = APIClient()
        client.force_authenticate(self.user)
        released = client.delete(f"/api/holds/{hold_data['hold_id']}/")
        self.assertEqual(released.status_code, 200)
        self.assertEqual(Hold.objects.get(pk=hold_data["hold_id"]).status, Hold.Status.CANCELLED)
        self.assertEqual(SeatClaim.objects.filter(released_at__isnull=True).count(), 0)

    def test_my_holds_and_bookings_follow_reservation_lifecycle(self):
        held = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        create_hold(user=self.other, event_id=self.event.pk, seat_ids=[self.seats[1].pk])
        client = APIClient()
        client.force_authenticate(self.user)
        holds = client.get("/api/holds/").json()
        self.assertEqual([item["id"] for item in holds], [held["hold_id"]])
        self.assertEqual(holds[0]["seats"], ["A1"])
        self.assertEqual(client.get("/api/bookings/").json(), [])

        confirmed = client.post(
            f"/api/holds/{held['hold_id']}/confirm/",
            {"hold_token": held["hold_token"]}, format="json",
        )
        self.assertEqual(confirmed.status_code, 201)
        self.assertEqual(client.get("/api/holds/").json(), [])
        bookings = client.get("/api/bookings/").json()
        self.assertEqual(bookings[0]["id"], confirmed.json()["id"])
        self.assertEqual(bookings[0]["seats"], ["A1"])

    def test_partial_unique_constraint_blocks_second_live_claim(self):
        hold1 = Hold.objects.create(
            user=self.user,
            event=self.event,
            token_digest="a" * 64,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        hold2 = Hold.objects.create(
            user=self.other,
            event=self.event,
            token_digest="b" * 64,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        SeatClaim.objects.create(event_seat=self.inventory[0], hold=hold1)
        with self.assertRaises(IntegrityError):
            SeatClaim.objects.create(event_seat=self.inventory[0], hold=hold2)

    def test_event_seat_rejects_negative_price_and_seat_claim_clean_checks_event(self):
        other_event = Event.objects.create(
            venue=self.venue,
            title="Other Show",
            start_time=timezone.now() + timedelta(days=5),
            end_time=timezone.now() + timedelta(days=5, hours=2),
        )
        from django.db import transaction

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EventSeat.objects.create(event=other_event, seat=self.seats[0], price=Decimal("-1.00"))

        valid_es = EventSeat.objects.create(event=other_event, seat=self.seats[0], price=Decimal("10.00"))
        hold = Hold.objects.create(
            user=self.user,
            event=self.event,
            token_digest="d" * 64,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        with self.assertRaises(ValidationError):
            SeatClaim(event_seat=valid_es, hold=hold).clean()

    def test_confirm_retries_on_booking_reference_collision(self):
        first = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        second = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[1].pk])
        confirm_booking(user=self.user, hold_id=first["hold_id"], token=first["hold_token"])
        dup_ref = Booking.objects.get(hold_id=first["hold_id"]).booking_reference.lower()
        with patch("apps.core.services.secrets.token_hex", side_effect=[dup_ref, "abcde12345"]):
            booking, created = confirm_booking(
                user=self.user, hold_id=second["hold_id"], token=second["hold_token"]
            )
        self.assertTrue(created)
        self.assertEqual(booking.booking_reference, "ABCDE12345")

    def test_api_discovery_and_seat_map_never_exposes_holder(self):
        create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        client = APIClient()
        self.assertEqual(client.get("/api/events/").status_code, 200)
        data = client.get(f"/api/events/{self.event.pk}/seats/").json()
        seats = data["zones"][0]["seats"]
        self.assertEqual(len(seats), 8)
        self.assertEqual(seats[0]["status"], "HELD")
        self.assertEqual(seats[1]["status"], "AVAILABLE")
        # Ensure holder identity is never leaked.
        for seat in seats:
            self.assertNotIn("held_by", seat)
            self.assertNotIn("user", seat)
            self.assertNotIn("email", seat)

    def test_seat_map_omits_seats_without_event_inventory(self):
        unlisted = Seat.objects.create(
            zone=self.zone,
            row_label="Z",
            seat_number=99,
            display_label="Z99",
            grid_row=5,
            grid_column=1,
        )
        client = APIClient()
        seats = client.get(f"/api/events/{self.event.pk}/seats/").json()["zones"][0]["seats"]
        self.assertNotIn(unlisted.pk, [seat["id"] for seat in seats])

    def test_seat_map_and_my_bookings_avoid_n_plus_one_queries(self):
        for i in range(4):
            zone = VenueZone.objects.create(venue=self.venue, name=f"Extra {i}", display_order=i + 1)
            seat = Seat.objects.create(
                zone=zone, row_label="X", seat_number=1, display_label=f"X{i}", grid_row=1, grid_column=1
            )
            EventSeat.objects.create(event=self.event, seat=seat, price=Decimal("200.00"))
            held = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[seat.pk])
            confirm_booking(user=self.user, hold_id=held["hold_id"], token=held["hold_token"])

        client = APIClient()
        client.force_authenticate(self.user)
        with self.assertNumQueries(5):
            self.assertEqual(client.get(f"/api/events/{self.event.pk}/seats/").status_code, 200)
        with self.assertNumQueries(4):
            resp = client.get("/api/bookings/")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(len(resp.json()), 4)

    def test_unauthorized_endpoints_return_401(self):
        client = APIClient()
        self.assertEqual(client.get("/api/bookings/").status_code, 401)
        self.assertEqual(client.get("/api/auth/me/").status_code, 401)
        self.assertEqual(
            client.post("/api/holds/", {"event_id": self.event.pk, "seat_ids": [self.seats[0].pk]}, format="json").status_code,
            401,
        )

    def test_release_after_confirm_returns_409(self):
        hold_data = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        confirm_booking(user=self.user, hold_id=hold_data["hold_id"], token=hold_data["hold_token"])
        with self.assertRaises(ReservationError) as ctx:
            release_hold(user=self.user, hold_id=hold_data["hold_id"])
        self.assertEqual(ctx.exception.status_code, 409)

    def test_cancel_confirmed_booking_frees_seats_for_rebooking(self):
        hold_data = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        booking, _ = confirm_booking(
            user=self.user, hold_id=hold_data["hold_id"], token=hold_data["hold_token"]
        )

        # Another user cannot cancel someone else's booking.
        other_client = APIClient()
        other_client.force_authenticate(self.other)
        self.assertEqual(other_client.post(f"/api/bookings/{booking.pk}/cancel/").status_code, 404)

        # Owner cancels booking -> seats freed, hold & booking marked cancelled.
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post(f"/api/bookings/{booking.pk}/cancel/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "CANCELLED")
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(Hold.objects.get(pk=hold_data["hold_id"]).status, Hold.Status.CANCELLED)
        self.assertEqual(SeatClaim.objects.filter(released_at__isnull=True).count(), 0)

        # Idempotent retry.
        retry = client.post(f"/api/bookings/{booking.pk}/cancel/")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["status"], "CANCELLED")

        # Another user can now hold and book the exact same seat.
        new_hold = create_hold(user=self.other, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        new_booking, created = confirm_booking(
            user=self.other, hold_id=new_hold["hold_id"], token=new_hold["hold_token"]
        )
        self.assertTrue(created)
        self.assertEqual(new_booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(new_booking.booking_seats.count(), 1)

    def test_cancel_booking_for_started_or_past_event_returns_409(self):
        hold_data = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        booking, _ = confirm_booking(
            user=self.user, hold_id=hold_data["hold_id"], token=hold_data["hold_token"]
        )
        Event.objects.filter(pk=self.event.pk).update(
            start_time=timezone.now() - timedelta(minutes=5),
            end_time=timezone.now() + timedelta(hours=1),
        )
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post(f"/api/bookings/{booking.pk}/cancel/")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], "event_started")
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(SeatClaim.objects.filter(hold_id=hold_data["hold_id"], released_at__isnull=True).count(), 1)

    def test_reusing_idempotency_key_across_holds_returns_409(self):
        hold1 = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        confirm_booking(
            user=self.user,
            hold_id=hold1["hold_id"],
            token=hold1["hold_token"],
            idempotency_key="shared-key",
        )
        hold2 = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[1].pk])
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post(
            f"/api/holds/{hold2['hold_id']}/confirm/",
            {"hold_token": hold2["hold_token"]},
            format="json",
            HTTP_IDEMPOTENCY_KEY="shared-key",
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], "idempotency_key_reused")
        self.assertEqual(Booking.objects.count(), 1)

    def test_malformed_json_and_wrong_types_return_400(self):
        client = APIClient()
        cache.clear()
        self.assertEqual(client.post("/api/auth/login/", ["bad"], format="json").status_code, 400)
        self.assertEqual(client.post("/api/auth/register/", ["bad"], format="json").status_code, 400)
        self.assertEqual(
            client.post("/api/auth/register/", {"name": "A", "email": ["a@b.com"], "password": 12345678}, format="json").status_code,
            400,
        )

        client.force_authenticate(self.user)
        self.assertEqual(client.post("/api/holds/", ["bad"], format="json").status_code, 400)
        self.assertEqual(
            client.post("/api/holds/", {"event_id": True, "seat_ids": [self.seats[0].pk]}, format="json").status_code,
            400,
        )
        self.assertEqual(
            client.post("/api/holds/", {"event_id": self.event.pk, "seat_ids": [True]}, format="json").status_code,
            400,
        )
        self.assertEqual(
            client.post("/api/holds/", {"event_id": self.event.pk, "seat_ids": [self.seats[0].pk + 0.9]}, format="json").status_code,
            400,
        )
        held = create_hold(user=self.user, event_id=self.event.pk, seat_ids=[self.seats[0].pk])
        self.assertEqual(
            client.post(f"/api/holds/{held['hold_id']}/confirm/", ["bad"], format="json").status_code,
            400,
        )
        self.assertEqual(
            client.post(
                f"/api/holds/{held['hold_id']}/confirm/",
                {"hold_token": held["hold_token"], "idempotency_key": ["k"]},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                f"/api/holds/{held['hold_id']}/confirm/",
                {"hold_token": 12345},
                format="json",
            ).status_code,
            400,
        )


class ThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="throttle@example.test", email="throttle@example.test", password="test-password-123"
        )

    def tearDown(self):
        cache.clear()

    def test_auth_login_rate_limit_enforced(self):
        client = APIClient()
        statuses = [
            client.post(
                "/api/auth/login/",
                {"email": "nobody@example.test", "password": "wrong-password"},
                format="json",
                HTTP_X_FORWARDED_FOR=f"198.51.100.{i}",
            ).status_code
            for i in range(11)
        ]
        self.assertEqual(statuses[:10], [401] * 10)
        self.assertEqual(statuses[10], 429)

    def test_hold_rate_limit_enforced(self):
        client = APIClient()
        client.force_authenticate(self.user)
        # GET uses separate holds_read bucket (60/minute) and does not exhaust write bucket (30/minute).
        read_statuses = [client.get("/api/holds/").status_code for _ in range(35)]
        self.assertEqual(read_statuses, [200] * 35)

        write_statuses = [
            client.post("/api/holds/", {"event_id": 9999, "seat_ids": [1]}, format="json").status_code
            for _ in range(31)
        ]
        self.assertEqual(write_statuses[:30], [400] * 30)
        self.assertEqual(write_statuses[30], 429)
        # confirm shares the holds write bucket and is throttled too.
        self.assertEqual(
            client.post("/api/holds/9999/confirm/", {"hold_token": "tok"}, format="json").status_code,
            429,
        )


class AuthValidationTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_register_validates_email_length_and_password_strength(self):
        client = APIClient()
        bad_payloads = [
            {"name": "A", "email": "@", "password": "Strong-Password-99!"},
            {"name": "A", "email": "a" * 150 + "@b.com", "password": "Strong-Password-99!"},
            {"name": "A", "email": "weak@example.test", "password": "password"},
            {"name": "A", "email": "longpw@example.test", "password": "X" * 129},
        ]
        for payload in bad_payloads:
            resp = client.post("/api/auth/register/", payload, format="json")
            self.assertEqual(resp.status_code, 400, msg=payload)

        ok = client.post(
            "/api/auth/register/",
            {"name": "Good User", "email": "good@example.test", "password": "Unique-Horse-Battery-99!"},
            format="json",
        )
        self.assertEqual(ok.status_code, 201)

    def test_login_and_register_enforce_csrf_for_anonymous_clients(self):
        User.objects.create_user(
            username="csrfuser@example.test",
            email="csrfuser@example.test",
            password="Unique-Horse-Battery-99!",
        )
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(
            client.post(
                "/api/auth/login/",
                {"email": "csrfuser@example.test", "password": "Unique-Horse-Battery-99!"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            client.post(
                "/api/auth/register/",
                {"name": "Csrf", "email": "newcsrf@example.test", "password": "Unique-Horse-Battery-99!"},
                format="json",
            ).status_code,
            403,
        )

        # With valid CSRF cookie + header, both endpoints succeed.
        token = client.get("/api/csrf/").cookies["csrftoken"].value
        reg = client.post(
            "/api/auth/register/",
            {"name": "Csrf", "email": "newcsrf@example.test", "password": "Unique-Horse-Battery-99!"},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(reg.status_code, 201)
        token = client.cookies["csrftoken"].value
        client.post("/api/auth/logout/", HTTP_X_CSRFTOKEN=token)
        token = client.get("/api/csrf/").cookies["csrftoken"].value
        login_resp = client.post(
            "/api/auth/login/",
            {"email": "csrfuser@example.test", "password": "Unique-Horse-Battery-99!"},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(login_resp.status_code, 200)

    def test_register_integrity_error_returns_409(self):
        client = APIClient()
        with patch.object(User.objects, "create_user", side_effect=IntegrityError("duplicate")):
            resp = client.post(
                "/api/auth/register/",
                {"name": "Race", "email": "race@example.test", "password": "Unique-Horse-Battery-99!"},
                format="json",
            )
        self.assertEqual(resp.status_code, 409)


class ProductionSettingsTests(TestCase):
    def _run_settings_check(self, extra_env, *args):
        backend_dir = Path(__file__).resolve().parents[2]
        env = {k: v for k, v in os.environ.items() if k not in ("DJANGO_DEBUG", "DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "DJANGO_SECURE_SSL_REDIRECT", "DJANGO_SECURE_HSTS_SECONDS")}
        env["DATABASE_URL"] = "sqlite:///:memory:"
        env.update(extra_env)
        return subprocess.run(
            [sys.executable, "manage.py", *(args or ("check",))],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_production_rejects_weak_secret_and_wildcard_host(self):
        bad_secret = self._run_settings_check(
            {"DJANGO_DEBUG": "false", "DJANGO_SECRET_KEY": "local-only-change-before-deploy", "DJANGO_ALLOWED_HOSTS": "example.com"}
        )
        self.assertNotEqual(bad_secret.returncode, 0)
        self.assertIn("ImproperlyConfigured", bad_secret.stderr)

        wildcard_host = self._run_settings_check(
            {"DJANGO_DEBUG": "false", "DJANGO_SECRET_KEY": "x" * 60, "DJANGO_ALLOWED_HOSTS": "*"}
        )
        self.assertNotEqual(wildcard_host.returncode, 0)
        self.assertIn("ImproperlyConfigured", wildcard_host.stderr)

    def test_production_includes_vercel_deployment_hosts(self):
        backend_dir = Path(__file__).resolve().parents[2]
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("DJANGO_DEBUG", "DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL")
        }
        env.update(
            {
                "DATABASE_URL": "sqlite:///:memory:",
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "DJANGO_DEBUG": "false",
                "DJANGO_SECRET_KEY": "test-only-random-secret-key-0123456789abcdefghijklmnopqr",
                "DJANGO_ALLOWED_HOSTS": "seatflow-api.vercel.app",
                "VERCEL_URL": "seatflow-abc123.vercel.app",
                "VERCEL_BRANCH_URL": "seatflow-git-main.vercel.app",
                "VERCEL_PROJECT_PRODUCTION_URL": "seatflow-api.vercel.app",
            }
        )
        result = subprocess.run(
            [sys.executable, "-c", "import django; django.setup(); from django.conf import settings; print(','.join(settings.ALLOWED_HOSTS))"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr + result.stdout)
        hosts = result.stdout.strip().split(",")
        self.assertEqual(
            hosts,
            ["seatflow-api.vercel.app", "seatflow-abc123.vercel.app", "seatflow-git-main.vercel.app"],
        )

    def test_production_deploy_check_passes_with_strong_settings(self):
        result = self._run_settings_check(
            {
                "DJANGO_DEBUG": "false",
                "DJANGO_SECRET_KEY": "test-only-random-secret-key-0123456789abcdefghijklmnopqr",
                "DJANGO_ALLOWED_HOSTS": "seatflow.example.com",
                "DJANGO_SECURE_HSTS_PRELOAD": "true",
            },
            "check",
            "--deploy",
            "--fail-level",
            "WARNING",
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr + result.stdout)

    def test_seed_demo_skips_demo_user_when_debug_false(self):
        from django.core.management import call_command

        with override_settings(DEBUG=False):
            with patch.dict(os.environ, {"SEED_DEMO_USER": "", "DEMO_USER_PASSWORD": ""}, clear=False):
                call_command("seed_demo", verbosity=0)
        self.assertFalse(User.objects.filter(username="demo@seatflow.local").exists())

        with override_settings(DEBUG=True):
            call_command("seed_demo", verbosity=0)
        self.assertTrue(User.objects.filter(username="demo@seatflow.local").exists())

    def test_ci_workflow_pins_actions_and_enforces_deploy_check(self):
        import re

        ci_path = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci.yml"
        text = ci_path.read_text(encoding="utf-8")
        uses = re.findall(r"uses:\s+([^\s]+)", text)
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, r"@[0-9a-f]{40}$", msg=f"Unpinned action ref: {ref}")
        self.assertIn("check --deploy --fail-level WARNING", text)

    def test_cors_preflight_allows_idempotency_key_header(self):
        from django.conf import settings

        client = APIClient()
        origin = settings.CORS_ALLOWED_ORIGINS[0]
        resp = client.options(
            "/api/holds/1/confirm/",
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type,x-csrftoken,idempotency-key",
        )
        self.assertEqual(resp.status_code, 200)
        allow_headers = resp.headers.get("Access-Control-Allow-Headers", "").lower()
        self.assertIn("idempotency-key", allow_headers)

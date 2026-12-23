import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q


class Venue(models.Model):
    name = models.CharField(max_length=160)
    slug = models.SlugField(unique=True)
    address = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    timezone = models.CharField(max_length=64, default="Asia/Kolkata")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class VenueZone(models.Model):
    venue = models.ForeignKey(Venue, on_delete=models.CASCADE, related_name="zones")
    name = models.CharField(max_length=100)
    display_order = models.PositiveSmallIntegerField(default=0)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["display_order", "name"]
        constraints = [models.UniqueConstraint(fields=["venue", "name"], name="unique_zone_per_venue")]

    def __str__(self):
        return f"{self.venue.name} - {self.name}"


class Seat(models.Model):
    class SeatType(models.TextChoices):
        STANDARD = "STANDARD", "Standard"
        PREMIUM = "PREMIUM", "Premium"
        ACCESSIBLE = "ACCESSIBLE", "Accessible"

    zone = models.ForeignKey(VenueZone, on_delete=models.CASCADE, related_name="seats")
    row_label = models.CharField(max_length=12)
    seat_number = models.PositiveSmallIntegerField()
    display_label = models.CharField(max_length=32)
    grid_row = models.PositiveSmallIntegerField()
    grid_column = models.PositiveSmallIntegerField()
    seat_type = models.CharField(max_length=12, choices=SeatType.choices, default=SeatType.STANDARD)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["grid_row", "grid_column"]
        constraints = [
            models.UniqueConstraint(fields=["zone", "row_label", "seat_number"], name="unique_seat_label_in_zone"),
            models.UniqueConstraint(fields=["zone", "grid_row", "grid_column"], name="unique_seat_grid_cell"),
        ]

    def __str__(self):
        return f"{self.zone.name} {self.display_label}"


class Event(models.Model):
    class BookingStatus(models.TextChoices):
        OPEN = "OPEN", "Open"
        CLOSED = "CLOSED", "Closed"
        CANCELLED = "CANCELLED", "Cancelled"

    venue = models.ForeignKey(Venue, on_delete=models.PROTECT, related_name="events")
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    booking_status = models.CharField(max_length=12, choices=BookingStatus.choices, default=BookingStatus.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_time"]
        indexes = [models.Index(fields=["booking_status", "start_time"])]
        constraints = [models.CheckConstraint(condition=Q(end_time__gt=F("start_time")), name="event_end_after_start")]

    def __str__(self):
        return self.title


class EventSeat(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="event_seats")
    seat = models.ForeignKey(Seat, on_delete=models.PROTECT, related_name="event_seats")
    price = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "seat"], name="unique_seat_inventory_per_event"),
            models.CheckConstraint(condition=Q(price__gte=0), name="event_seat_price_non_negative"),
        ]

    def __str__(self):
        return f"{self.event.title} - {self.seat.display_label}"


class Hold(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="holds")
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="holds")
    token_digest = models.CharField(max_length=64, db_index=True)
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["event", "status", "expires_at"]),
        ]

    def __str__(self):
        return f"Hold #{self.pk} ({self.status})"


class SeatClaim(models.Model):
    event_seat = models.ForeignKey(EventSeat, on_delete=models.PROTECT, related_name="claims")
    hold = models.ForeignKey(Hold, on_delete=models.CASCADE, related_name="claims")
    released_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["event_seat"],
                condition=Q(released_at__isnull=True),
                name="one_live_claim_per_seat",
            ),
        ]
        indexes = [
            models.Index(fields=["hold", "released_at"]),
        ]

    def clean(self):
        if self.event_seat_id and self.hold_id and self.event_seat.event_id != self.hold.event_id:
            raise ValidationError("SeatClaim event_seat must belong to the same event as hold.")

    def __str__(self):
        state = "live" if self.released_at is None else "released"
        return f"Claim #{self.pk} on EventSeat #{self.event_seat_id} ({state})"


class Booking(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = "CONFIRMED", "Confirmed"
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings")
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="bookings")
    hold = models.OneToOneField(Hold, on_delete=models.PROTECT, related_name="booking")
    booking_reference = models.CharField(max_length=14, unique=True, db_index=True)
    idempotency_key = models.CharField(max_length=128, blank=True, default="")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.CONFIRMED)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "idempotency_key"],
                condition=Q(idempotency_key__gt=""),
                name="unique_booking_idempotency_per_user",
            )
        ]

    def __str__(self):
        return f"Booking {self.booking_reference}"


class BookingSeat(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="booking_seats")
    event_seat = models.ForeignKey(EventSeat, on_delete=models.PROTECT, related_name="booking_allocations")
    price_at_booking = models.DecimalField(max_digits=9, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

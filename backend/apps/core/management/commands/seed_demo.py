import os
from decimal import Decimal
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import Event, EventSeat, Seat, Venue, VenueZone

User = get_user_model()


class Command(BaseCommand):
    help = "Create reproducible local demo venues, seats, events, and inventory."

    def handle(self, *args, **options):
        plans = [
            ("The Meridian Hall", "meridian-hall", "12 Marine Drive, Mumbai", [("Platinum", 5), ("Balcony", 4)]),
            ("Cedar Live Arena", "cedar-live", "44 Residency Road, Bengaluru", [("Gold", 4), ("General", 5)]),
        ]
        for venue_name, slug, address, zone_plans in plans:
            venue, _ = Venue.objects.update_or_create(
                slug=slug,
                defaults={"name": venue_name, "address": address, "description": "A welcoming live performance venue."},
            )
            for zi, (zone_name, rows) in enumerate(zone_plans):
                zone, _ = VenueZone.objects.update_or_create(
                    venue=venue,
                    name=zone_name,
                    defaults={"display_order": zi, "description": f"{zone_name} seating"},
                )
                for row_index in range(rows):
                    row_label = chr(ord("A") + row_index)
                    for number in range(1, 9):
                        Seat.objects.update_or_create(
                            zone=zone,
                            row_label=row_label,
                            seat_number=number,
                            defaults={
                                "display_label": f"{row_label}{number}",
                                "grid_row": row_index + 1,
                                "grid_column": number,
                                "seat_type": (
                                    Seat.SeatType.PREMIUM
                                    if zone_name in ("Platinum", "Gold")
                                    else Seat.SeatType.STANDARD
                                ),
                            },
                        )

        event_plans = [
            ("Jazz Under the Stars", "meridian-hall", 19),
            ("The City Lights Tour", "meridian-hall", 28),
            ("Cedar Sessions: Live", "cedar-live", 23),
        ]
        for title, slug, day in event_plans:
            venue = Venue.objects.get(slug=slug)
            start = timezone.make_aware(datetime(2030, 12, day, 16, 0))
            event, _ = Event.objects.update_or_create(
                venue=venue,
                title=title,
                defaults={
                    "description": "An evening of live music and local artists.",
                    "start_time": start,
                    "end_time": start + timedelta(hours=3),
                    "booking_status": Event.BookingStatus.OPEN,
                },
            )
            for seat in Seat.objects.filter(zone__venue=venue, is_active=True).select_related("zone"):
                price = Decimal("1500.00") if seat.seat_type == Seat.SeatType.PREMIUM else Decimal("800.00")
                EventSeat.objects.get_or_create(event=event, seat=seat, defaults={"price": price})

        # Only create the demo account in DEBUG mode or when explicitly opted in with DEMO_USER_PASSWORD.
        seed_demo_user = settings.DEBUG or os.getenv("SEED_DEMO_USER", "").lower() == "true"
        if seed_demo_user:
            demo_email = "demo@seatflow.local"
            demo_password = os.getenv("DEMO_USER_PASSWORD") or ("demo-password-123" if settings.DEBUG else "")
            if not demo_password:
                self.stdout.write(self.style.WARNING("Skipping demo user: set DEMO_USER_PASSWORD when DEBUG is false."))
            elif not User.objects.filter(username=demo_email).exists():
                User.objects.create_user(
                    username=demo_email,
                    email=demo_email,
                    password=demo_password,
                    first_name="Demo Guest",
                )

        self.stdout.write(self.style.SUCCESS("Demo venues, zones, seats, events, and inventory are ready."))

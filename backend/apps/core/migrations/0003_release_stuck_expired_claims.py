from django.db import migrations
from django.utils import timezone


def release_stuck_expired_claims(apps, schema_editor):
    SeatClaim = apps.get_model("core", "SeatClaim")
    SeatClaim.objects.filter(
        hold__status="expired",
        released_at__isnull=True,
    ).update(released_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_alter_booking_status_alter_bookingseat_event_seat"),
    ]

    operations = [
        migrations.RunPython(release_stuck_expired_claims, migrations.RunPython.noop),
    ]

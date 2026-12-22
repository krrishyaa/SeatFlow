from django.contrib import admin

from .models import Booking, BookingSeat, Event, EventSeat, Hold, Seat, SeatClaim, Venue, VenueZone


@admin.register(Venue)
class VenueAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "timezone", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "slug", "address")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(VenueZone)
class VenueZoneAdmin(admin.ModelAdmin):
    list_display = ("name", "venue", "display_order")
    list_filter = ("venue",)
    search_fields = ("name", "venue__name")


@admin.register(Seat)
class SeatAdmin(admin.ModelAdmin):
    list_display = ("display_label", "zone", "row_label", "seat_number", "seat_type", "is_active")
    list_filter = ("zone__venue", "zone", "seat_type", "is_active")
    search_fields = ("display_label", "row_label")


class EventSeatInline(admin.TabularInline):
    model = EventSeat
    extra = 0
    raw_id_fields = ("seat",)


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("title", "venue", "start_time", "end_time", "booking_status")
    list_filter = ("booking_status", "venue")
    search_fields = ("title", "venue__name")
    inlines = (EventSeatInline,)


@admin.register(EventSeat)
class EventSeatAdmin(admin.ModelAdmin):
    list_display = ("event", "seat", "price")
    list_filter = ("event", "seat__zone")
    raw_id_fields = ("event", "seat")


class SeatClaimInline(admin.TabularInline):
    model = SeatClaim
    extra = 0
    readonly_fields = ("event_seat", "released_at", "created_at")


@admin.register(Hold)
class HoldAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "event", "status", "expires_at", "created_at")
    list_filter = ("status", "event")
    readonly_fields = ("token_digest", "created_at", "updated_at")
    inlines = (SeatClaimInline,)


@admin.register(SeatClaim)
class SeatClaimAdmin(admin.ModelAdmin):
    list_display = ("id", "event_seat", "hold", "released_at", "created_at")
    list_filter = ("released_at",)
    raw_id_fields = ("event_seat", "hold")


class BookingSeatInline(admin.TabularInline):
    model = BookingSeat
    extra = 0
    readonly_fields = ("event_seat", "price_at_booking", "created_at")


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ("booking_reference", "user", "event", "status", "confirmed_at")
    list_filter = ("status", "event")
    search_fields = ("booking_reference", "user__email")
    readonly_fields = ("id", "booking_reference", "created_at", "confirmed_at")
    inlines = (BookingSeatInline,)

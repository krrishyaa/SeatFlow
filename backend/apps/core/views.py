from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from .auth import CookieSessionAuthentication
from .models import Booking, Event, EventSeat, Hold, SeatClaim
from .services import ReservationError, cancel_booking, confirm_booking, create_hold, release_hold

User = get_user_model()


class AuthRateThrottle(SimpleRateThrottle):
    scope = "auth"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class HoldRateThrottle(SimpleRateThrottle):
    scope = "holds"

    def get_cache_key(self, request, view):
        ident = request.user.pk if request.user and request.user.is_authenticated else self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class HoldReadRateThrottle(HoldRateThrottle):
    scope = "holds_read"


def _json_dict(request):
    return request.data if isinstance(request.data, dict) else None


@ensure_csrf_cookie
def csrf(request):
    return JsonResponse({"detail": "CSRF cookie set"})


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok"})


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def register(request):
    CookieSessionAuthentication().enforce_csrf(request)
    data = _json_dict(request)
    if data is None:
        return Response({"detail": "Request body must be a JSON object."}, status=400)
    raw_email = data.get("email", "")
    raw_password = data.get("password", "")
    raw_name = data.get("name", "")
    if not all(isinstance(v, str) for v in (raw_email, raw_password, raw_name)):
        return Response({"detail": "Name, email, and password must be strings."}, status=400)
    email = raw_email.strip().lower()
    password = raw_password
    name = raw_name.strip()
    if not email or len(email) > 150 or not name:
        return Response(
            {"detail": "Name, valid email (max 150 characters), and password are required."},
            status=400,
        )
    try:
        validate_email(email)
    except ValidationError:
        return Response({"detail": "Enter a valid email address."}, status=400)
    if len(password) < 8 or len(password) > 128:
        return Response({"detail": "Password must be between 8 and 128 characters."}, status=400)
    try:
        validate_password(password, user=User(username=email, email=email, first_name=name[:150]))
    except ValidationError as exc:
        return Response({"detail": " ".join(exc.messages)}, status=400)
    if User.objects.filter(username=email).exists():
        return Response({"detail": "An account with this email already exists."}, status=409)
    try:
        user = User.objects.create_user(username=email, email=email, password=password, first_name=name[:150])
    except IntegrityError:
        return Response({"detail": "An account with this email already exists."}, status=409)
    login(request, user)
    return Response({"id": user.pk, "email": user.email, "name": user.first_name}, status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def auth_login(request):
    CookieSessionAuthentication().enforce_csrf(request)
    data = _json_dict(request)
    if data is None:
        return Response({"detail": "Request body must be a JSON object."}, status=400)
    raw_email = data.get("email", "")
    raw_password = data.get("password", "")
    if not isinstance(raw_email, str) or not isinstance(raw_password, str):
        return Response({"detail": "Email and password must be strings."}, status=400)
    email = raw_email.strip().lower()
    user = authenticate(request, username=email, password=raw_password)
    if not user:
        return Response({"detail": "Email or password is incorrect."}, status=401)
    login(request, user)
    return Response({"id": user.pk, "email": user.email, "name": user.first_name})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def auth_logout(request):
    logout(request)
    return Response(status=204)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def auth_me(request):
    return Response({"id": request.user.pk, "email": request.user.email, "name": request.user.first_name})


def event_data(event):
    return {
        "id": event.pk,
        "title": event.title,
        "description": event.description,
        "start_time": event.start_time,
        "end_time": event.end_time,
        "booking_status": event.booking_status,
        "venue": {
            "id": event.venue_id,
            "name": event.venue.name,
            "address": event.venue.address,
            "timezone": event.venue.timezone,
        },
    }


@api_view(["GET"])
@permission_classes([AllowAny])
def events(request):
    qs = (
        Event.objects.filter(
            booking_status=Event.BookingStatus.OPEN,
            start_time__gt=timezone.now(),
            venue__is_active=True,
        )
        .select_related("venue")
        .order_by("start_time")
    )
    return Response([event_data(event) for event in qs])


@api_view(["GET"])
@permission_classes([AllowAny])
def event_detail(request, event_id):
    event = Event.objects.filter(pk=event_id).select_related("venue").first()
    if not event:
        return Response({"detail": "Event not found."}, status=404)
    return Response(event_data(event))


@api_view(["GET"])
@permission_classes([AllowAny])
def seat_map(request, event_id):
    event = Event.objects.filter(pk=event_id).select_related("venue").first()
    if not event:
        return Response({"detail": "Event not found."}, status=404)
    now = timezone.now()

    inventory_by_seat = {
        es.seat_id: es for es in EventSeat.objects.filter(event=event).select_related("seat")
    }
    live_claims = (
        SeatClaim.objects.filter(event_seat__event=event, released_at__isnull=True)
        .select_related("hold")
    )
    claim_status_by_event_seat = {}
    for claim in live_claims:
        if claim.hold.status == Hold.Status.CONFIRMED:
            claim_status_by_event_seat[claim.event_seat_id] = "BOOKED"
        elif claim.hold.status == Hold.Status.ACTIVE and claim.hold.expires_at > now:
            claim_status_by_event_seat[claim.event_seat_id] = "HELD"

    zones = []
    for zone in event.venue.zones.prefetch_related("seats").all():
        seats = []
        for seat in zone.seats.all():
            if not seat.is_active:
                continue
            es = inventory_by_seat.get(seat.id)
            if es is None:
                continue
            state = claim_status_by_event_seat.get(es.id, "AVAILABLE")
            seats.append(
                {
                    "id": seat.id,
                    "label": seat.display_label,
                    "row": seat.row_label,
                    "number": seat.seat_number,
                    "grid_row": seat.grid_row,
                    "grid_column": seat.grid_column,
                    "type": seat.seat_type,
                    "price": str(es.price),
                    "status": state,
                }
            )
        zones.append({"id": zone.id, "name": zone.name, "description": zone.description, "seats": seats})
    return Response({"event": event_data(event), "zones": zones})


def service_response(fn):
    try:
        return fn()
    except (TypeError, ValueError):
        return Response({"detail": "Invalid request data."}, status=400)
    except ReservationError as exc:
        return Response({"detail": str(exc), "code": exc.code}, status=exc.status_code)


class HoldView(APIView):
    permission_classes = [IsAuthenticated]

    def get_throttles(self):
        return [HoldReadRateThrottle() if self.request.method == "GET" else HoldRateThrottle()]

    def get(self, request):
        holds = (
            Hold.objects.filter(user=request.user, status=Hold.Status.ACTIVE, expires_at__gt=timezone.now())
            .select_related("event__venue")
            .prefetch_related("claims__event_seat__seat")
            .order_by("-created_at")
        )
        return Response([
            {
                "id": item.pk,
                "expires_at": item.expires_at,
                "event": event_data(item.event),
                "seats": [claim.event_seat.seat.display_label for claim in item.claims.all()
                          if claim.released_at is None],
            }
            for item in holds
        ])

    def post(self, request):
        def run():
            data = _json_dict(request)
            if data is None:
                return Response({"detail": "Request body must be a JSON object."}, status=400)
            result = create_hold(
                user=request.user,
                event_id=data.get("event_id"),
                seat_ids=data.get("seat_ids", []),
            )
            return Response(result, status=201)

        return service_response(run)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([HoldRateThrottle])
def confirm(request, hold_id):
    def run():
        data = _json_dict(request)
        if data is None:
            return Response({"detail": "Request body must be a JSON object."}, status=400)
        token = data.get("hold_token", "")
        if not isinstance(token, str) or not token:
            return Response({"detail": "hold_token is required."}, status=400)
        header_key = request.headers.get("Idempotency-Key")
        body_key = data.get("idempotency_key", "")
        if header_key is not None:
            key = header_key
        elif isinstance(body_key, str):
            key = body_key
        else:
            return Response({"detail": "Idempotency-Key must be a string."}, status=400)
        booking, created = confirm_booking(
            user=request.user,
            hold_id=hold_id,
            token=token,
            idempotency_key=key,
        )
        return Response(booking_data(booking), status=201 if created else 200)

    return service_response(run)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
@throttle_classes([HoldRateThrottle])
def release(request, hold_id):
    def run():
        released = release_hold(user=request.user, hold_id=hold_id)
        return Response({"released": released}, status=200)

    return service_response(run)


def booking_data(booking):
    return {
        "id": str(booking.id),
        "reference": booking.booking_reference,
        "status": booking.status,
        "created_at": booking.created_at,
        "confirmed_at": booking.confirmed_at,
        "event": event_data(booking.event),
        "seats": [
            x.event_seat.seat.display_label
            for x in booking.booking_seats.all()
        ],
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def my_bookings(request):
    qs = (
        Booking.objects.filter(user=request.user)
        .select_related("event__venue")
        .prefetch_related("booking_seats__event_seat__seat")
        .order_by("-created_at")
    )
    return Response([booking_data(item) for item in qs])


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([HoldRateThrottle])
def cancel_user_booking(request, booking_id):
    def run():
        booking, _ = cancel_booking(user=request.user, booking_id=booking_id)
        return Response(booking_data(booking), status=200)

    return service_response(run)

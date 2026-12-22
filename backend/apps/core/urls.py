from django.urls import path
from . import views

urlpatterns = [
    path("health/", views.health),
    path("csrf/", views.csrf),
    path("auth/register/", views.register),
    path("auth/login/", views.auth_login),
    path("auth/logout/", views.auth_logout),
    path("auth/me/", views.auth_me),
    path("events/", views.events),
    path("events/<int:event_id>/", views.event_detail),
    path("events/<int:event_id>/seats/", views.seat_map),
    path("holds/", views.HoldView.as_view()),
    path("holds/<int:hold_id>/confirm/", views.confirm),
    path("holds/<int:hold_id>/", views.release),
    path("bookings/", views.my_bookings),
    path("bookings/<uuid:booking_id>/cancel/", views.cancel_user_booking),
]

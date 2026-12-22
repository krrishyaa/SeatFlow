from rest_framework.authentication import SessionAuthentication


class CookieSessionAuthentication(SessionAuthentication):
    """Session auth that advertises a challenge header so unauthenticated calls return 401."""

    def authenticate_header(self, request):
        return 'Session realm="api"'

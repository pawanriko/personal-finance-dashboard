"""Rate-limit throttles, mirroring Hivora's auth limits.

Login allows 10 attempts/minute/IP and signup 5/minute/IP;
password-reset requests get 5/minute/IP (reset-mail flooding) and
reset confirmation 10/minute/IP (token guessing).
CSV import creation/confirmation is capped per user, since parsing
an upload is the most expensive request in the app. Rates live in
settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]; general API
traffic is covered by the default user/anon throttles there.

The auth throttles key on client IP regardless of whether the
request already carries a session (DRF's AnonRateThrottle would skip
authenticated requests, letting a logged-in session brute-force
another account's password). The IP comes from REMOTE_ADDR via
DRF's get_ident — client-supplied forwarding headers are not trusted
for rate limiting (NUM_PROXIES is unset), same as Hivora.
"""

from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle


class _IpRateThrottle(SimpleRateThrottle):
    """Throttle by client IP, authenticated or not."""

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class LoginRateThrottle(_IpRateThrottle):
    scope = "login"


class SignupRateThrottle(_IpRateThrottle):
    scope = "signup"


class PasswordResetRateThrottle(_IpRateThrottle):
    scope = "password_reset"


class PasswordResetConfirmRateThrottle(_IpRateThrottle):
    scope = "password_reset_confirm"


class CsvImportRateThrottle(UserRateThrottle):
    scope = "csv_import"

"""Auth policy numbers in one place, so the tests and the docs quote the same values."""
from datetime import timedelta

SESSION_IDLE = timedelta(days=30)
SESSION_ABSOLUTE = timedelta(days=90)
# A sliding refresh writes to the database at most this often per session.
SESSION_REFRESH_EVERY = timedelta(minutes=5)
# A session waiting for its 2FA code or for enrolment lives this long.
PENDING_TTL = timedelta(minutes=15)

STEP_UP_MAX_AGE = timedelta(minutes=15)

LOCK_WINDOW = timedelta(minutes=15)
MAX_FAILURES_PER_ACCOUNT = 5
MAX_FAILURES_PER_IP = 20

INVITE_TTL = timedelta(days=7)
RECOVERY_CODE_COUNT = 10

PASSWORD_MIN = 12
PASSWORD_MAX = 256

TOTP_PERIOD = 30
TOTP_DIGITS = 6
# Codes from one step before or after the current one are accepted (clock skew up to 30 s each way).
TOTP_SKEW_STEPS = 1
TOTP_ISSUER = "binary-signals"

COOKIE_NAME_SECURE = "__Host-bsdash_session"
COOKIE_NAME_DEV = "bsdash_session"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "bsdash"

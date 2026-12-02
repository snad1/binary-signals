"""Password hashing, random tokens, recovery codes, TOTP and encryption at rest."""
import base64
import hashlib
import hmac
import logging
import secrets
from datetime import datetime

import pyotp
import segno
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..settings import MIN_SECRET_KEY_LEN
from . import policy

log = logging.getLogger(__name__)

# argon2-cffi defaults are argon2id with the RFC 9106 low-memory profile (t=3, m=64 MiB, p=4).
_hasher = PasswordHasher()
# Verified against when the email is unknown, so a wrong email costs the same time as a wrong password.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant-cost check: always runs one argon2 verification, even when there is no user."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def new_token() -> str:
    """256-bit random token for cookies and invite links."""
    return secrets.token_urlsafe(32)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def email_key(email: str) -> str:
    return sha256_hex(email.strip().lower())


_RC_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_recovery_code() -> str:
    """16 characters from a 32-letter alphabet (80 bits), shown as XXXX-XXXX-XXXX-XXXX."""
    raw = "".join(secrets.choice(_RC_ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    return sha256_hex(normalize_recovery_code(code))


class SecretBox:
    """Fernet (AES-128-CBC + HMAC-SHA256) with a key derived from DASHBOARD_SECRET_KEY by HKDF.

    `purpose` gives each kind of secret its own key, so a TOTP ciphertext can never be decrypted as a PO session.
    """

    def __init__(self, master_key: str, purpose: str):
        if len(master_key) < MIN_SECRET_KEY_LEN:
            raise ValueError(f"DASHBOARD_SECRET_KEY must be at least {MIN_SECRET_KEY_LEN} characters")
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"bsdash-v1", info=purpose.encode()).derive(
            master_key.encode())
        self._fernet = Fernet(base64.urlsafe_b64encode(key))

    def encrypt(self, plaintext: str) -> bytes:
        return self._fernet.encrypt(plaintext.encode())

    def decrypt(self, ciphertext: bytes) -> str:
        try:
            return self._fernet.decrypt(ciphertext).decode()
        except InvalidToken:
            raise ValueError("ciphertext does not decrypt with the current DASHBOARD_SECRET_KEY") from None


def new_totp_secret() -> str:
    return pyotp.random_base32(32)


def _totp(secret: str) -> pyotp.TOTP:
    return pyotp.TOTP(secret, digits=policy.TOTP_DIGITS, interval=policy.TOTP_PERIOD)


def totp_uri(secret: str, email: str) -> str:
    return _totp(secret).provisioning_uri(name=email, issuer_name=policy.TOTP_ISSUER)


def qr_svg_data_url(uri: str) -> str:
    """The otpauth URI as an inline SVG QR code, rendered here so the secret never goes to a third party."""
    return segno.make(uri, error="m").svg_data_uri(scale=6, border=2, dark="#000000", light="#ffffff")


def totp_step(at: datetime) -> int:
    return int(at.timestamp()) // policy.TOTP_PERIOD


def totp_code_at(secret: str, step: int) -> str:
    return _totp(secret).at(step * policy.TOTP_PERIOD)


def match_totp(secret: str, code: str, at: datetime, last_step: int | None) -> int | None:
    """Time step the code belongs to, or None. A step at or before `last_step` was already used: rejected."""
    code = code.strip().replace(" ", "")
    if len(code) != policy.TOTP_DIGITS or not code.isdigit():
        return None
    now_step = totp_step(at)
    found = None
    for step in range(now_step - policy.TOTP_SKEW_STEPS, now_step + policy.TOTP_SKEW_STEPS + 1):
        if hmac.compare_digest(totp_code_at(secret, step), code):
            found = step
    if found is None or (last_step is not None and found <= last_step):
        return None
    return found

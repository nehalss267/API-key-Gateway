from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass

KEY_PREFIX = "qk"
PUBLIC_ID_BYTES = 8
SECRET_BYTES = 32


class InvalidKeyFormat(ValueError):
    pass


@dataclass(frozen=True)
class GeneratedKey:
    credential: str
    public_key_id: str
    secret: str
    display_prefix: str


def generate_public_key_id() -> str:
    return secrets.token_hex(PUBLIC_ID_BYTES)


def generate_key() -> GeneratedKey:
    public_key_id = generate_public_key_id()
    secret = secrets.token_urlsafe(SECRET_BYTES)
    credential = f"{KEY_PREFIX}_{public_key_id}_{secret}"
    return GeneratedKey(
        credential=credential,
        public_key_id=public_key_id,
        secret=secret,
        display_prefix=f"{KEY_PREFIX}_{public_key_id[:4]}...",
    )


def parse_key(credential: str) -> tuple[str, str]:
    """Split a credential into (public_key_id, secret). Raises InvalidKeyFormat."""
    if not credential.startswith(f"{KEY_PREFIX}_"):
        raise InvalidKeyFormat("invalid prefix")
    remainder = credential[len(KEY_PREFIX) + 1 :]
    public_key_id, sep, secret = remainder.partition("_")
    if not sep or not public_key_id or not secret:
        raise InvalidKeyFormat("malformed credential")
    if len(public_key_id) != PUBLIC_ID_BYTES * 2:
        raise InvalidKeyFormat("invalid public key id")
    return public_key_id, secret


def digest_secret(secret: str, pepper: str) -> str:
    return hmac.new(pepper.encode("utf-8"), secret.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_secret(secret: str, pepper: str, expected_digest: str) -> bool:
    computed = digest_secret(secret, pepper)
    return hmac.compare_digest(computed, expected_digest)


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def idempotency_fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

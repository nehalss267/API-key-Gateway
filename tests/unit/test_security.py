from __future__ import annotations

import pytest

from app.core.security import (
    InvalidKeyFormat,
    digest_secret,
    generate_key,
    parse_key,
    verify_secret,
)


def test_generated_key_round_trips() -> None:
    generated = generate_key()
    public_key_id, secret = parse_key(generated.credential)
    assert public_key_id == generated.public_key_id
    assert secret == generated.secret
    assert generated.credential.startswith("qk_")


def test_display_prefix_does_not_reveal_secret() -> None:
    generated = generate_key()
    assert generated.secret not in generated.display_prefix
    assert generated.credential not in generated.display_prefix


def test_digest_is_pepper_dependent() -> None:
    secret = "super-secret-value"
    assert digest_secret(secret, "pepper-a") != digest_secret(secret, "pepper-b")
    assert verify_secret(secret, "pepper-a", digest_secret(secret, "pepper-a"))
    assert not verify_secret(secret, "pepper-a", digest_secret(secret, "pepper-b"))


@pytest.mark.parametrize(
    "credential",
    ["", "not-a-key", "qk_short_secret", "qk_0123456789abcdef", "bearer qk_x"],
)
def test_invalid_formats_are_rejected(credential: str) -> None:
    with pytest.raises(InvalidKeyFormat):
        parse_key(credential)

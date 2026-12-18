"""The owner passphrase hash: round trip, and every way a stored value can be refused."""

from __future__ import annotations

import pytest

from mcp_synology.web.passphrase import hash_passphrase, parse_passphrase_hash, verify_passphrase
from tests.web.conftest import PASSPHRASE


def test_the_right_passphrase_passes_and_a_wrong_one_does_not(password_hash: str) -> None:
    assert verify_passphrase(PASSPHRASE, password_hash)
    assert not verify_passphrase(PASSPHRASE + "x", password_hash)


def test_each_hash_has_its_own_salt() -> None:
    assert hash_passphrase("same") != hash_passphrase("same")


def test_the_stored_form_has_no_dollar_sign(password_hash: str) -> None:
    # Compose would read a $ in an env file as a variable.
    assert "$" not in password_hash
    assert password_hash.startswith("scrypt:16384:8:5:")


@pytest.mark.parametrize(
    ("stored", "words"),
    [
        ("bcrypt:whatever", "unknown format"),
        ("scrypt:16384:8:5:salt", "unknown format"),
        ("scrypt:x:8:5:c2FsdA:ZGlnZXN0", "damaged"),
        ("scrypt:16384:8:5:!!!:ZGlnZXN0", "damaged"),
        ("scrypt:1024:8:5:c2FsdA:ZGlnZXN0", "unsupported"),
        ("scrypt:16384:4:5:c2FsdA:ZGlnZXN0", "unsupported"),
        ("scrypt:16384:8:0:c2FsdA:ZGlnZXN0", "unsupported"),
        ("scrypt:1048576:8:5:c2FsdA:ZGlnZXN0", "unsupported"),
        ("scrypt:16384:8:5:c2FsdA:", "unsupported"),
    ],
)
def test_a_value_that_is_not_a_hash_is_refused_with_advice(stored: str, words: str) -> None:
    with pytest.raises(ValueError, match=words) as caught:
        parse_passphrase_hash(stored)
    assert "mcp-synology hash-password" in str(caught.value)

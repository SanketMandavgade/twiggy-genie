"""Password and token handling.

Passwords are low-entropy, so they get a deliberately slow, memory-hard hash (argon2id).
Tokens are 256 random bits, so a fast SHA-256 is enough and lets us look them up by hash.
"""
import asyncio
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

TOKEN_PREFIX = "tg_"  # recognisable by secret scanners
MAX_TOKEN_LENGTH = 200  # reject absurd input before hashing it

_hasher = PasswordHasher()  # argon2id with the library's current recommended parameters
# Verified against when the email is unknown, so unknown and wrong-password logins take similar time.
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-real-password")


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hasher.hash, password)  # CPU-heavy: keep it off the event loop


async def verify_password(stored_hash: str | None, password: str) -> bool:
    def check() -> bool:
        try:
            return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
        except (VerificationError, InvalidHashError):
            return False
    return await asyncio.to_thread(check)

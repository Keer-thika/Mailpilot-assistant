"""Encryption of secrets at rest (OAuth tokens)."""
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings


class TokenCryptoError(RuntimeError):
    pass


def _fernet(key: str | None = None) -> Fernet:
    key = key or get_settings().token_encryption_key
    if not key:
        raise TokenCryptoError("TOKEN_ENCRYPTION_KEY is not set")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise TokenCryptoError("TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from exc


def encrypt(plaintext: str, key: str | None = None) -> str:
    return _fernet(key).encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str, key: str | None = None) -> str:
    try:
        return _fernet(key).decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise TokenCryptoError("Cannot decrypt token (wrong key or corrupted data)") from exc

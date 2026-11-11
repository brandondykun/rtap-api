"""RS256 signing and verification keys, and the public JWKS."""

import functools
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from jwt.algorithms import RSAAlgorithm


def _dev_key_path() -> Path:
    return Path(settings.BASE_DIR) / ".jwt-dev-key.pem"


def _dev_private_pem() -> str:
    """Create (once) and reuse a local key file, readable only by its owner."""
    if not settings.JWT_ALLOW_DEV_KEY:
        raise ImproperlyConfigured("JWT_PRIVATE_KEY is not set and JWT_ALLOW_DEV_KEY is off")
    path = _dev_key_path()
    if not path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # Another process created it first; use theirs.
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
    return path.read_text()


@functools.cache
def _load_private(pem: str) -> rsa.RSAPrivateKey:
    return serialization.load_pem_private_key(pem.encode(), password=None)


@functools.cache
def _load_public(pem: str) -> rsa.RSAPublicKey:
    return serialization.load_pem_public_key(pem.encode())


def signing_key() -> tuple[str, rsa.RSAPrivateKey]:
    pem = settings.JWT_PRIVATE_KEY or _dev_private_pem()
    return settings.JWT_KEY_ID, _load_private(pem)


def verification_keys() -> dict[str, rsa.RSAPublicKey]:
    kid, private_key = signing_key()
    found = {kid: private_key.public_key()}
    if bool(settings.JWT_PREVIOUS_PUBLIC_KEY) != bool(settings.JWT_PREVIOUS_KEY_ID):
        # Half a key change would silently stop old tokens verifying; fail loudly instead.
        raise ImproperlyConfigured(
            "Set both JWT_PREVIOUS_PUBLIC_KEY and JWT_PREVIOUS_KEY_ID, or neither."
        )
    if settings.JWT_PREVIOUS_PUBLIC_KEY:
        found.setdefault(
            settings.JWT_PREVIOUS_KEY_ID, _load_public(settings.JWT_PREVIOUS_PUBLIC_KEY)
        )
    return found


def jwks() -> dict:
    return {
        "keys": [
            {**RSAAlgorithm.to_jwk(key, as_dict=True), "kid": kid, "alg": "RS256", "use": "sig"}
            for kid, key in verification_keys().items()
        ]
    }

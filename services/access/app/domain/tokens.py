import secrets
import time
from dataclasses import dataclass

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.config import Settings
from app.domain.errors import AccessError
from app.domain.policy import ROLES


def ulid() -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    number = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(alphabet[(number >> (5 * shift)) & 31] for shift in reversed(range(26)))


@dataclass(frozen=True)
class Actor:
    subject: str
    roles: list[str]
    spaces: list[str]


class Tokens:
    def __init__(self, settings: Settings):
        self.public = {}
        self.private = {}
        self.kid = settings.act_signing_kid
        for kid, pem in settings.act_keys.items():
            key = serialization.load_pem_public_key(pem.encode())
            if not isinstance(key, Ed25519PublicKey):
                raise ValueError("ACT_KEYS must contain Ed25519 public keys")
            self.public[kid] = key
        for kid, pem in settings.act_private_keys.items():
            key = serialization.load_pem_private_key(pem.encode(), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise ValueError("ACT_PRIVATE_KEYS must contain Ed25519 private keys")
            if (
                kid not in self.public
                or self.public[kid].public_bytes_raw() != key.public_key().public_bytes_raw()
            ):
                raise ValueError("Each private key must match ACT_KEYS")
            self.private[kid] = key
        if self.kid is not None and self.kid not in self.private:
            raise ValueError("ACT_SIGNING_KID must select a configured private key")

    def issue(self, subject: str, roles: list[str], spaces: list[str], sid: str, ttl: int) -> str:
        if self.kid is None:
            raise AccessError(503, "SIGNING_UNAVAILABLE", "No signing key configured")
        now = int(time.time())
        return jwt.encode(
            {"iss": "access", "aud": "consultant-internal", "sub": subject,
             "roles": roles, "spaces": spaces, "sid": sid, "jti": ulid(), "iat": now, "exp": now + ttl},
            self.private[self.kid], algorithm="EdDSA", headers={"kid": self.kid},
        )

    def verify(self, token: str) -> Actor:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "EdDSA" or header.get("kid") not in self.public:
                raise ValueError("Unknown signing key")
            claims = jwt.decode(
                token, self.public[header["kid"]], algorithms=["EdDSA"],
                audience="consultant-internal", issuer="access",
                options={"require": ["iss", "aud", "sub", "roles", "spaces", "sid", "jti", "iat", "exp"]},
            )
            if not isinstance(claims["sub"], str) or not claims["sub"]:
                raise ValueError("Invalid subject")
            if claims["aud"] != "consultant-internal":
                raise ValueError("Invalid audience")
            if not isinstance(claims["roles"], list) or any(r not in ROLES for r in claims["roles"]):
                raise ValueError("Invalid roles")
            if not isinstance(claims["spaces"], list) or any(
                not isinstance(s, str) for s in claims["spaces"]
            ):
                raise ValueError("Invalid spaces")
            if not isinstance(claims["sid"], str) or not isinstance(claims["jti"], str):
                raise ValueError("Invalid session or token id")
            if claims["exp"] - claims["iat"] > 120 or claims["exp"] <= claims["iat"]:
                raise ValueError("Invalid lifetime")
            return Actor(claims["sub"], claims["roles"], claims["spaces"])
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise AccessError(401, "UNAUTHORIZED", "Invalid act token") from exc

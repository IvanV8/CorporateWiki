import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.domain.errors import AccessError
from app.domain.tokens import Tokens


def test_signed_claims_and_roundtrip(settings):
    tokens = Tokens(settings)
    token = tokens.issue("alice", ["viewer"], ["hr", "shared"], "session-1", 60)
    claims = jwt.decode(
        token, settings.act_keys["test"], algorithms=["EdDSA"], audience="consultant-internal",
    )
    assert set(claims) == {"iss", "aud", "sub", "roles", "spaces", "sid", "jti", "iat", "exp"}
    assert jwt.get_unverified_header(token)["kid"] == "test"
    assert claims["exp"] - claims["iat"] == 60
    assert len(claims["jti"]) == 26
    assert claims["sid"] == "session-1"
    assert tokens.verify(token).spaces == ["hr", "shared"]


@pytest.mark.parametrize("failure", ["expired", "foreign_key", "audience", "kid", "missing_claim"])
def test_invalid_token_rejected(settings, failure):
    tokens = Tokens(settings)
    token = tokens.issue("alice", ["viewer"], ["hr"], "s", 60)
    claims = jwt.decode(token, options={"verify_signature": False})
    key = settings.act_private_keys["test"]
    kid = "test"
    if failure == "expired":
        claims.update(iat=int(time.time()) - 120, exp=int(time.time()) - 60)
    elif failure == "foreign_key":
        key = Ed25519PrivateKey.generate()
    elif failure == "audience":
        claims["aud"] = "documents"
    elif failure == "kid":
        kid = "unknown"
    else:
        del claims["spaces"]
    token = jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": kid})
    with pytest.raises(AccessError) as error:
        tokens.verify(token)
    assert error.value.status == 401


def test_rotation_verifies_previous_key(settings):
    tokens = Tokens(settings)
    token = tokens.issue("alice", ["viewer"], ["hr"], "s", 60)
    verify_only = Tokens(settings.model_copy(update={"act_private_keys": {}, "act_signing_kid": None}))
    assert verify_only.verify(token).subject == "alice"

"""Validate browser subscriptions and encrypt delivery through the selected push provider."""

import base64
import json
import re
from urllib.parse import urlsplit


def encode_key(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def validate_subscription(value):
    from cryptography.hazmat.primitives.asymmetric import ec

    if not isinstance(value, dict) or value.keys() - {"endpoint", "expirationTime", "keys"}:
        raise ValueError("Invalid push subscription.")
    endpoint = value.get("endpoint")
    if (
        not isinstance(endpoint, str)
        or len(endpoint) > 4096
        or not endpoint.isascii()
        or any(c.isspace() or ord(c) < 32 or c in "\\#" for c in endpoint)
    ):
        raise ValueError("Invalid push endpoint.")
    address = urlsplit(endpoint)
    host = address.hostname or ""
    if (
        address.scheme != "https"
        or address.port not in (None, 443)
        or "@" in address.netloc
        or not address.path.strip("/")
        or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::443)?", address.netloc)
        or not (
            host.endswith(".push.apple.com")
            or host in {"fcm.googleapis.com", "updates.push.services.mozilla.com"}
        )
    ):
        raise ValueError("Use an Apple, Chrome, or Firefox HTTPS push endpoint.")
    keys = value.get("keys")
    if not isinstance(keys, dict) or keys.keys() != {"auth", "p256dh"}:
        raise ValueError("Invalid push encryption keys.")
    for name, size in (("auth", 16), ("p256dh", 65)):
        key = keys[name]
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}={0,2}", key):
            raise ValueError("Invalid push encryption key.")
        data = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
        if len(data) != size or key.rstrip("=") != encode_key(data):
            raise ValueError("Invalid push encryption key.")
        if name == "p256dh":
            if data[0] != 4:
                raise ValueError("Expected an uncompressed P-256 point.")
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), data)
    return {"endpoint": endpoint, "keys": keys}


def generate_keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    return (
        encode_key(
            private.private_bytes(
                serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        ),
        encode_key(
            private.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
        ),
    )


def send(subscription, payload, private_key, origin, urgency):
    import requests
    from pywebpush import webpush, WebPushException

    class ProviderSession(requests.Session):
        def post(self, url, **kwargs):
            kwargs["allow_redirects"] = False
            return super().post(url, **kwargs)

    # py-vapid validates the contact as an HTTPS hostname without a port.
    # Only the signing contact changes. Links use the full public origin.
    host = urlsplit(origin).hostname
    if not host:
        raise ValueError("Missing notification service host.")
    with ProviderSession() as session:
        session.trust_env = False
        try:
            response = webpush(
                validate_subscription(subscription),
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=private_key,
                vapid_claims={"sub": f"https://{host}"},
                ttl=86400,
                timeout=10,
                headers={"Urgency": urgency},
                requests_session=session,
            )
        except WebPushException as error:
            response = error.response
            if response is None:
                raise
        return response.status_code, response.headers.get("Retry-After")

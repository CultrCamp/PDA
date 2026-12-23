"""RFC 8291 Appendix A test vector check for aes128gcm payload encryption."""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from pda_notifications.webpush import decrypt_payload_for_test, encrypt_payload


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def test_rfc8291_appendix_a_encryption_vector() -> None:
    plaintext = b"When I grow up, I want to be a watermelon"
    ua_private = _b64url_decode("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94")
    ua_public = _b64url_decode(
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
    )
    auth_secret = _b64url_decode("BTBZMqHH6r4Tts7J_aSIgg")
    as_private = _b64url_decode("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")
    as_public = _b64url_decode(
        "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
    )
    salt = _b64url_decode("DGv6ra1nlYgDCS1FRnbzlw")

    sender_private = ec.derive_private_key(
        int.from_bytes(as_private, "big"), ec.SECP256R1()
    )
    assert (
        sender_private.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        == as_public
    )

    body = encrypt_payload(
        plaintext,
        receiver_public_key=ua_public,
        receiver_auth_secret=auth_secret,
        salt=salt,
        sender_private_key=sender_private,
    )
    # RFC 8291 Section 5 expected message body (header + ciphertext).
    expected = _b64url_decode(
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
        "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
        "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )
    assert body == expected

    receiver = ec.derive_private_key(int.from_bytes(ua_private, "big"), ec.SECP256R1())
    assert (
        decrypt_payload_for_test(
            body, receiver_private_key=receiver, receiver_auth_secret=auth_secret
        )
        == plaintext
    )

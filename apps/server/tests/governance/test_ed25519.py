"""Ed25519 correctness pinned to RFC 8032 §7.1 test vectors (ErgalicsStudio P0-4).

The skill-signing gate ships a pure-Python Ed25519; these vectors prove it is
byte-standard (a signature produced here verifies in any RFC 8032 implementation
and vice versa). Tamper / malformed inputs must fail closed (False, never raise).
"""

from __future__ import annotations

import pytest

from polynoia.governance import ed25519

# RFC 8032 §7.1 — (secret seed, public key, message, signature), all hex.
VECTORS = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


@pytest.mark.parametrize(("sk", "pk", "msg", "sig"), VECTORS)
def test_publickey_matches_rfc8032(sk, pk, msg, sig) -> None:
    assert ed25519.publickey(bytes.fromhex(sk)).hex() == pk


@pytest.mark.parametrize(("sk", "pk", "msg", "sig"), VECTORS)
def test_sign_matches_rfc8032(sk, pk, msg, sig) -> None:
    out = ed25519.sign(bytes.fromhex(msg), bytes.fromhex(sk), bytes.fromhex(pk))
    assert out.hex() == sig


@pytest.mark.parametrize(("sk", "pk", "msg", "sig"), VECTORS)
def test_verify_accepts_rfc8032(sk, pk, msg, sig) -> None:
    assert ed25519.verify(bytes.fromhex(sig), bytes.fromhex(msg), bytes.fromhex(pk))


def test_sign_verify_roundtrip() -> None:
    sk = bytes(range(32))
    pk = ed25519.publickey(sk)
    msg = b"polynoia skill manifest\x00\xff"
    sig = ed25519.sign(msg, sk)
    assert ed25519.verify(sig, msg, pk)


def test_verify_rejects_tampered_message() -> None:
    sk = bytes(range(32))
    pk = ed25519.publickey(sk)
    sig = ed25519.sign(b"original", sk)
    assert not ed25519.verify(sig, b"tampered", pk)


def test_verify_rejects_tampered_signature() -> None:
    sk = bytes(range(32))
    pk = ed25519.publickey(sk)
    sig = bytearray(ed25519.sign(b"m", sk))
    sig[0] ^= 0x01
    assert not ed25519.verify(bytes(sig), b"m", pk)


def test_verify_rejects_wrong_key() -> None:
    sk = bytes(range(32))
    other_pk = ed25519.publickey(bytes(range(1, 33)))
    sig = ed25519.sign(b"m", sk)
    assert not ed25519.verify(sig, b"m", other_pk)


def test_verify_fails_closed_on_malformed() -> None:
    pk = ed25519.publickey(bytes(range(32)))
    assert not ed25519.verify(b"short", b"m", pk)
    assert not ed25519.verify(b"\x00" * 64, b"m", b"shortkey")
    assert not ed25519.verify(b"\x00" * 64, b"m", pk)


def test_publickey_rejects_wrong_seed_length() -> None:
    with pytest.raises(ValueError):
        ed25519.publickey(b"too-short")
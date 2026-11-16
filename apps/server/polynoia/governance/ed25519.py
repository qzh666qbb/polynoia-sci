"""Pure-Python Ed25519 (RFC 8032) — zero-dependency provenance signing.

Borrowed PATTERN from ErgalicsStudio's plugin-signing.ts / crypto-primitives.ts
(MIT), which implements Ed25519 + SHA-256 in pure TS BigInt to avoid WebCrypto
compatibility pitfalls. Polynoia's server has no guaranteed host crypto CLI, so
the skill-signing gate ships its own portable, byte-standard implementation
rather than depending on a transitive ``cryptography`` wheel.

This is the public-domain reference algorithm (Bernstein et al.), NOT novel
crypto. Correctness is pinned to the RFC 8032 §7.1 test vectors in
tests/governance/test_ed25519.py. SHA-512 comes from stdlib hashlib.

Honest boundary (mirrors SECURITY.md): a signature proves ORIGIN (who signed these
exact bytes), never behavior safety. The last line of defense stays the approval
handshake + host boundary. Signing is orthogonal to per-call permission.
"""

from __future__ import annotations

import hashlib

# edwards25519 field / group parameters (RFC 8032 §5.1).
_P = 2**255 - 19
_Q = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)  # sqrt(-1) mod p


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _add(p1: tuple, p2: tuple) -> tuple:
    """Extended-coordinate point addition on edwards25519."""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    dd = z1 * 2 * z2 % _P
    e, f, g, h = b - a, dd - c, dd + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s: int, p: tuple) -> tuple:
    q = (0, 1, 1, 0)  # neutral element
    while s > 0:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _recover_x(y: int, sign: int) -> int | None:
    """Recover the x coordinate from y + sign bit (RFC 8032 §5.1.3)."""
    if y >= _P:
        return None
    x2 = (y * y - 1) * _inv(_D * y * y + 1) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


# Base point B (RFC 8032 §5.1.5): By = 4/5, Bx = recover_x(By, 0).
_BY = 4 * _inv(5) % _P
_BX = _recover_x(_BY, 0)
_B = (_BX, _BY, 1, _BX * _BY % _P)


def _encode_point(p: tuple) -> bytes:
    x, y, z, _t = p
    zi = _inv(z)
    x = x * zi % _P
    y = y * zi % _P
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    return bytes(
        sum(bits[i * 8 + j] << j for j in range(8)) for i in range(32)
    )


def _decode_point(s: bytes) -> tuple | None:
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _clamp(h: bytes) -> int:
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a


def _hint(m: bytes) -> int:
    return int.from_bytes(_sha512(m), "little") % _Q


def publickey(sk: bytes) -> bytes:
    """Derive the 32-byte public key from a 32-byte secret seed (RFC 8032 §5.1.5)."""
    if len(sk) != 32:
        raise ValueError("ed25519 secret key must be 32 bytes")
    h = _sha512(sk)
    return _encode_point(_mul(_clamp(h), _B))


def sign(message: bytes, sk: bytes, pk: bytes | None = None) -> bytes:
    """Sign ``message`` with secret seed ``sk`` → 64-byte signature (RFC 8032 §5.1.6)."""
    if len(sk) != 32:
        raise ValueError("ed25519 secret key must be 32 bytes")
    if pk is None:
        pk = publickey(sk)
    h = _sha512(sk)
    a = _clamp(h)
    r = _hint(h[32:] + message)
    r_point = _mul(r, _B)
    r_bytes = _encode_point(r_point)
    k = _hint(r_bytes + pk + message)
    s_scalar = (r + k * a) % _Q
    return r_bytes + s_scalar.to_bytes(32, "little")


def verify(signature: bytes, message: bytes, pk: bytes) -> bool:
    """Verify a 64-byte signature over ``message`` against public key ``pk``.

    Returns False on any malformed input (never raises) — a verification gate
    must fail closed, not crash the importer.
    """
    if len(signature) != 64 or len(pk) != 32:
        return False
    r_bytes = signature[:32]
    r_point = _decode_point(r_bytes)
    a_point = _decode_point(pk)
    if r_point is None or a_point is None:
        return False
    s_scalar = int.from_bytes(signature[32:], "little")
    if s_scalar >= _Q:
        return False
    k = _hint(r_bytes + pk + message)
    # Check [S]B == R + [k]A (cofactorless verification, RFC 8032 §5.1.7).
    # Compare the NORMALIZED (encoded) points: equal affine points can carry
    # different extended-coordinate Z scaling, so a raw tuple compare is wrong.
    return _encode_point(_mul(s_scalar, _B)) == _encode_point(
        _add(r_point, _mul(k, a_point))
    )
"""RFC 8032 Ed25519 digital signature primitives (prefers `cryptography` C/Rust backend, falls back to pure Python).

Security notice:
- When the `cryptography` library is installed, signing and verification delegate to its audited,
  constant-time OpenSSL/Rust Ed25519 implementation (`BACKEND == "cryptography"`).
- When `cryptography` is unavailable in minimal CI environments, this module falls back to a
  pure-Python RFC 8032 implementation (`BACKEND == "pure_python_non_constant_time_fallback"`).
  Pure-Python big-integer scalar multiplication is NOT constant-time; production private-key
  signing MUST use `cryptography` or an isolated signing service.
"""
from __future__ import annotations

import hashlib
import secrets

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey as _CryptoEd25519PrivateKey,
        Ed25519PublicKey as _CryptoEd25519PublicKey,
    )
    from cryptography.hazmat.primitives import serialization as _crypto_serialization

    BACKEND = "cryptography"
except Exception:  # pragma: no cover - minimal stdlib-only environment
    _CryptoEd25519PrivateKey = None
    _CryptoEd25519PublicKey = None
    _crypto_serialization = None
    BACKEND = "pure_python_non_constant_time_fallback"

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = (4 * pow(5, _P - 2, _P)) % _P
_BX = _xrecover(_BY)
_B = (_BX % _P, _BY % _P, 1, (_BX * _BY) % _P)
_NEUTRAL = (0, 1, 1, 0)


def _point_add(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * t1 * t2 * _D) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalar_mul(pt: tuple[int, int, int, int], e: int) -> tuple[int, int, int, int]:
    acc = _NEUTRAL
    cur = pt
    k = e
    while k > 0:
        if k & 1:
            acc = _point_add(acc, cur)
        cur = _point_add(cur, cur)
        k >>= 1
    return acc


def _point_encode(pt: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = pt
    zi = pow(z, _P - 2, _P)
    x = (x * zi) % _P
    y = (y * zi) % _P
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _point_decode(s: bytes) -> tuple[int, int, int, int]:
    if len(s) != 32:
        raise ValueError("invalid Ed25519 point length")
    y = int.from_bytes(s, "little")
    sign = (y >> 255) & 1
    y &= (1 << 255) - 1
    if y >= _P:
        raise ValueError("invalid Ed25519 point coordinate")
    u = (y * y - 1) % _P
    v = (_D * y * y + 1) % _P
    if v == 0:
        raise ValueError("invalid Ed25519 point denominator")
    x2 = (u * pow(v, _P - 2, _P)) % _P
    if x2 == 0:
        if sign == 1:
            raise ValueError("invalid Ed25519 point sign")
        x = 0
    else:
        x = pow(x2, (_P + 3) // 8, _P)
        if (x * x - x2) % _P != 0:
            x = (x * _I) % _P
        if (x * x - x2) % _P != 0:
            raise ValueError("point not on Ed25519 curve")
        if (x & 1) != sign:
            x = _P - x
    return (x, y, 1, (x * y) % _P)


def _clamp_scalar(digest_low32: bytes) -> int:
    b = bytearray(digest_low32)
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return int.from_bytes(b, "little")


def generate_keypair() -> tuple[str, str]:
    """Generate a new (private_seed_hex, public_key_hex) Ed25519 keypair."""
    seed = secrets.token_bytes(32)
    pub = public_key_from_seed(seed)
    return seed.hex(), pub.hex()


def public_key_from_seed(seed: bytes) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    if _CryptoEd25519PrivateKey is not None and _crypto_serialization is not None:
        return _CryptoEd25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
            encoding=_crypto_serialization.Encoding.Raw,
            format=_crypto_serialization.PublicFormat.Raw,
        )
    h = _sha512(seed)
    a = _clamp_scalar(h[:32])
    return _point_encode(_scalar_mul(_B, a))


def sign_bytes(seed: bytes, message: bytes) -> bytes:
    """RFC 8032 deterministic Ed25519 signature (64 bytes)."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    if _CryptoEd25519PrivateKey is not None:
        return _CryptoEd25519PrivateKey.from_private_bytes(seed).sign(message)
    h = _sha512(seed)
    a = _clamp_scalar(h[:32])
    prefix = h[32:]
    pub = _point_encode(_scalar_mul(_B, a))

    r = int.from_bytes(_sha512(prefix + message), "little") % _L
    r_pt = _point_encode(_scalar_mul(_B, r))
    k = int.from_bytes(_sha512(r_pt + pub + message), "little") % _L
    s = (r + k * a) % _L
    return r_pt + s.to_bytes(32, "little")


def _is_prime_order_non_identity(encoded: bytes) -> bool:
    """Accept only canonical, non-identity points in Ed25519's prime-order subgroup."""
    try:
        point = _point_decode(encoded)
        identity_encoding = bytes([1]) + bytes(31)
        if _point_encode(point) == identity_encoding:
            return False
        return _point_encode(_scalar_mul(point, _L)) == identity_encoding
    except Exception:
        return False


def verify_bytes(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify RFC 8032 Ed25519 signature using ONLY the 32-byte public key."""
    if len(public_key) != 32 or len(signature) != 64:
        return False

    # Apply strict point and scalar checks BEFORE selecting either backend. Some native
    # Ed25519 APIs accept degenerate identity public keys/signature points unless callers
    # enforce prime-subgroup membership themselves.
    r_bytes = signature[:32]
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    if not _is_prime_order_non_identity(public_key):
        return False
    if not _is_prime_order_non_identity(r_bytes):
        return False

    if _CryptoEd25519PublicKey is not None:
        try:
            _CryptoEd25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        except Exception:
            return False
    try:
        a_pt = _point_decode(public_key)
        r_pt = _point_decode(r_bytes)
        k = int.from_bytes(_sha512(r_bytes + public_key + message), "little") % _L
        lhs = _scalar_mul(_B, s)
        rhs = _point_add(r_pt, _scalar_mul(a_pt, k))
        return _point_encode(lhs) == _point_encode(rhs)
    except Exception:
        return False

"""Cripto del portal Xuper, portada byte a byte desde Xuper-KMP.

- Clave: 48 hex = 24 bytes crudos; otra cadena = base64-sun recortada a 24 B.
- Request  = hex(ascii(base64-sun(3DES-ECB-PKCS5(json))))
- Response = inverso.
Verificado con el vector capturado de la app (CryptoTest.kt de Xuper-KMP).
"""
from __future__ import annotations

_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_TABLE = {c: i for i, c in enumerate(_ALPHABET)}


def sun_decode(s: str) -> bytes:
    """Base64 'sun': un carácter fuera del alfabeto vale 63 (no se descarta)."""
    out = bytearray()
    i = 0
    while i < len(s):
        chunk = s[i:i + 4]
        i += 4
        rem = len(chunk)
        if rem == 4 and chunk[3] == "=":
            rem = 3
        if rem >= 3 and chunk[2] == "=":
            rem = 2
        v = [(_TABLE.get(chunk[k], 63) if k < rem else 0) for k in range(4)]
        out.append(((v[0] << 2) | (v[1] >> 4)) & 0xFF)
        if rem >= 3:
            out.append((((v[1] & 0xF) << 4) | (v[2] >> 2)) & 0xFF)
        if rem >= 4:
            out.append((((v[2] & 3) << 6) | (v[3] & 0x3F)) & 0xFF)
    return bytes(out)


def sun_encode(data: bytes) -> str:
    sb = []
    i = 0
    while i + 3 <= len(data):
        n = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2]
        sb += [_ALPHABET[(n >> 18) & 0x3F], _ALPHABET[(n >> 12) & 0x3F],
               _ALPHABET[(n >> 6) & 0x3F], _ALPHABET[n & 0x3F]]
        i += 3
    rest = len(data) - i
    if rest == 1:
        n = data[i] << 16
        sb += [_ALPHABET[(n >> 18) & 0x3F], _ALPHABET[(n >> 12) & 0x3F], "=", "="]
    elif rest == 2:
        n = (data[i] << 16) | (data[i + 1] << 8)
        sb += [_ALPHABET[(n >> 18) & 0x3F], _ALPHABET[(n >> 12) & 0x3F],
               _ALPHABET[(n >> 6) & 0x3F], "="]
    return "".join(sb)


def _is_hex48(s: str) -> bool:
    return len(s) == 48 and all(c in "0123456789abcdefABCDEF" for c in s)


def derive_key(key_string: str) -> bytes:
    if _is_hex48(key_string):
        return bytes.fromhex(key_string)
    return sun_decode(key_string)[:24]


def _des3(key: bytes):
    try:
        from Crypto.Cipher import DES3
        return DES3.new(key, DES3.MODE_ECB)
    except ImportError:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        return _CryptographyAdapter(Cipher(TripleDES(key), modes.ECB()))


class _CryptographyAdapter:
    def __init__(self, cipher):
        self._cipher = cipher

    def encrypt(self, data: bytes) -> bytes:
        enc = self._cipher.encryptor()
        return enc.update(data) + enc.finalize()

    def decrypt(self, data: bytes) -> bytes:
        dec = self._cipher.decryptor()
        return dec.update(data) + dec.finalize()


def _pad(data: bytes, block: int = 8) -> bytes:
    pad_len = block - (len(data) % block)
    return data + bytes([pad_len]) * pad_len


def _unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad_len = data[-1]
    if pad_len < 1 or pad_len > len(data):
        raise ValueError("padding PKCS5 inválido")
    return data[:-pad_len]


def encrypt_request(json_text: str, key_string: str) -> str:
    key = derive_key(key_string)
    ct = _des3(key).encrypt(_pad(json_text.encode("utf-8")))
    b64 = sun_encode(ct)
    return b64.encode("ascii").hex()


def decrypt_response(hex_text: str, key_string: str) -> str:
    key = derive_key(key_string)
    raw = sun_decode(bytes.fromhex(hex_text).decode("ascii"))
    return _unpad(_des3(key).decrypt(raw)).decode("utf-8")

#!/usr/bin/env python3
"""Extrae candidatos (clave/build) de un APK, sin tocar nada.

Fuentes, en orden de fiabilidad (receta §16 de la skill xuper-cleanup):
1. Manifest: meta-data PORTAL_KEY (descifrada con la sign key vía base64-sun).
   Si viene vacío o no está, la clave NO está en el APK por esta vía.
2. Literales hex de 48 en dex y .so (clientes terceros tipo NetXus/modders).
3. Strings UUID (`8-4-4-4-12` hex) en el pool del dex: el framework fija su
   clave de portal desde una constante así (`k2.b.g()` en Mi Hogar devuelve
   una UUID hardcodeada y `fc.b.c()` la instala; sun-decodificarla da la clave).
4. Patrón de cabecera apkVer en el dex (`addHeader("apkVer","<n>")` y similares).

Todo candidato se verifica después contra el portal; aquí solo se recolecta.
Un APK oficial empaquetado (secneo/Jiagu) no dará candidatos: salida limpia
con la lista vacía y el aviso correspondiente (caso B de la skill).
"""
from __future__ import annotations

import re
import struct
import zipfile
from dataclasses import dataclass, field

try:
    from portal_crypto import derive_key
except ImportError:
    from .portal_crypto import derive_key

HEX48 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{48}(?![0-9a-fA-F])")
UUID_RE = re.compile(
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9a-fA-F])")
APKVER_RE = re.compile(r"""apkVer["'\s,:=()\x00]{0,16}?["']?(\d{4,6})["'\x00]""")


# --------------------------------------------------------------------- AXML
def _utf16_len(data: bytes, off: int) -> tuple[int, int]:
    n = struct.unpack_from("<H", data, off)[0]
    if n & 0x8000:
        n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", data, off + 2)[0]
        return n, off + 4
    return n, off + 2


def _utf8_len(data: bytes, off: int) -> tuple[int, int]:
    n = data[off]
    if n & 0x80:
        return ((n & 0x7F) << 8) | data[off + 1], off + 2
    return n, off + 1


def parse_string_pool(data: bytes, chunk_off: int) -> list[str]:
    """ResStringPoolHeader en chunk_off; devuelve las strings del pool."""
    _type, _hdr, _size, count, _styles, flags, strings_start, _s = struct.unpack_from(
        "<HHIIIIII", data, chunk_off)
    is_utf8 = bool(flags & 0x100)
    offsets_at = chunk_off + 28
    base = chunk_off + strings_start
    out = []
    for i in range(count):
        off = base + struct.unpack_from("<I", data, offsets_at + i * 4)[0]
        try:
            if is_utf8:
                _, p = _utf8_len(data, off)       # longitud en caracteres
                blen, p = _utf8_len(data, p)      # longitud en bytes
                out.append(data[p:p + blen].decode("utf-8", "replace"))
            else:
                n, p = _utf16_len(data, off)
                out.append(data[p:p + 2 * n].decode("utf-16-le", "replace"))
        except Exception:
            out.append("")
    return out


def parse_manifest(data: bytes) -> dict:
    """Devuelve {package, versionName, versionCode, meta: {name: value}, pool}.

    Parseo mínimo de AXML binario (solo lo necesario para el manifest).
    """
    result = {"package": "", "versionName": "", "versionCode": "", "meta": {}, "pool": []}
    if len(data) < 16 or struct.unpack_from("<H", data, 0)[0] != 0x0003:
        return result
    pool: list[str] = []
    off = 8
    while off + 8 <= len(data):
        ctype, _hdr, csize = struct.unpack_from("<HHI", data, off)
        if csize <= 0:
            break
        if ctype == 0x0001:  # string pool
            pool = parse_string_pool(data, off)
            result["pool"] = pool
        elif ctype == 0x0102 and pool:  # start element
            try:
                # attrExt (desde off+16): ns(4) name(4) attrStart(2) attrSize(2) attrCount(2)…
                name_idx = struct.unpack_from("<I", data, off + 20)[0]
                attr_start, _attr_size, attr_count = struct.unpack_from("<HHH", data, off + 24)
                elem = pool[name_idx] if name_idx < len(pool) else ""
                attrs = {}
                base = off + 16 + attr_start
                for a in range(attr_count):
                    aoff = base + a * 20
                    _ans, aname, raw, _sz, _r0, dtype, aval = struct.unpack_from(
                        "<IIIHBBI", data, aoff)
                    key = pool[aname] if aname < len(pool) else ""
                    if raw != 0xFFFFFFFF and raw < len(pool):
                        attrs[key] = pool[raw]
                    elif dtype == 0x03 and aval < len(pool):  # typed string
                        attrs[key] = pool[aval]
                    elif dtype in (0x10, 0x11):  # int / boolean-ish
                        attrs[key] = str(aval)
                    else:
                        attrs[key] = ""
                if elem == "manifest":
                    result["package"] = attrs.get("package", result["package"])
                    result["versionName"] = attrs.get("versionName", result["versionName"])
                    result["versionCode"] = attrs.get("versionCode", result["versionCode"])
                elif elem == "meta-data" and attrs.get("name"):
                    result["meta"][attrs["name"]] = attrs.get("value", "")
            except Exception:
                pass
        off += csize
    return result


# ------------------------------------------------------------------- escaneo
@dataclass
class Extraction:
    keys: list = field(default_factory=list)        # hex48 candidatos (ordenados por fuente)
    builds: list = field(default_factory=list)      # apkVer candidatos
    package: str = ""
    version_name: str = ""
    version_code: str = ""
    portal_key_present: bool = False
    notes: list = field(default_factory=list)

    def add_key(self, k: str):
        k = (k or "").strip().lower()
        if not k or not re.fullmatch(r"[0-9a-f]{48}", k) or k in self.keys:
            return
        # Descartar rellenos binarios (0000…, 6666…, abcabc…): una clave real
        # tiene entropía alta; estos falsos positivos salen de assets/dex.
        from collections import Counter
        counts = Counter(k)
        if len(counts) < 6 or counts.most_common(1)[0][1] > 40:
            return
        self.keys.append(k)

    def add_build(self, b: str):
        b = str(b or "").strip()
        if b.isdigit() and 4 <= len(b) <= 6 and b not in self.builds:
            self.builds.append(b)


_UUIDISH = re.compile(r"^[0-9a-zA-Z+\-/]{30,40}$")


def extract_from_apk(path: str) -> Extraction:
    ex = Extraction()
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        # 1) Manifest
        if "AndroidManifest.xml" in names:
            man = parse_manifest(zf.read("AndroidManifest.xml"))
            ex.package = man["package"]
            ex.version_name = man["versionName"]
            ex.version_code = man["versionCode"]
            ex.add_build(man["versionCode"])
            pk = (man["meta"].get("PORTAL_KEY") or "").strip()
            ex.portal_key_present = bool(pk)
            if pk:
                if re.fullmatch(r"[0-9a-fA-F]{48}", pk):
                    ex.add_key(pk)
                    ex.notes.append("PORTAL_KEY del manifest ya es hex48")
                else:
                    try:
                        ex.add_key(derive_key(pk).hex())
                        ex.notes.append("PORTAL_KEY del manifest derivada con sign key (base64-sun)")
                    except Exception as e:
                        ex.notes.append(f"PORTAL_KEY ilegible: {e}")
            else:
                ex.notes.append("PORTAL_KEY vacío/ausente en el manifest: la clave no está en el APK por esta vía")
            # Strings del pool con forma de clave (UUID runtime): derivar y ofrecer.
            for s in man["pool"]:
                if _UUIDISH.match(s) and "-" in s and len(s) >= 30:
                    try:
                        ex.add_key(derive_key(s).hex())
                    except Exception:
                        pass
        # 2) Dex y .so: literales hex48, UUIDs del marco y patrón apkVer
        uuid_noted = False
        for name in names:
            if name.endswith(".dex") or name.endswith(".so"):
                blob = zf.read(name).decode("latin-1")
                for m in HEX48.finditer(blob):
                    ex.add_key(m.group(0))
                # Búsqueda específica de Mi Hogar: la cadena salt CLIENT_META_SALT
                # (213f24ac-14b7-4c03-a209-383ead1b014f) que al derivarse con derive_key
                # produce el portalKey real (db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b).
                SALT_MIHOGAR = "213f24ac-14b7-4c03-a209-383ead1b014f"
                if SALT_MIHOGAR in blob:
                    try:
                        derived = derive_key(SALT_MIHOGAR).hex()
                        ex.add_key(derived)
                        ex.notes.append("PORTAL_KEY de Mi Hogar derivado de salt CLIENT_META_SALT del código")
                    except Exception as e:
                        ex.notes.append(f"Salt Mi Hogar presente pero derive_key falló: {e}")
                for m in UUID_RE.finditer(blob):
                    try:
                        ex.add_key(derive_key(m.group(0)).hex())
                        if not uuid_noted:
                            ex.notes.append("constante UUID en dex derivada (clave runtime del marco: k2.b.g → fc.b.c)")
                            uuid_noted = True
                    except Exception:
                        pass
                for m in APKVER_RE.finditer(blob):
                    ex.add_build(m.group(1))
    if not ex.keys:
        ex.notes.append("sin candidatos de clave: APK probablemente empaquetado (secneo/Jiagu) "
                        "o clave solo en runtime → caso B de la skill (emulador/Frida)")
    return ex


if __name__ == "__main__":
    import sys
    r = extract_from_apk(sys.argv[1])
    print(f"package={r.package} version={r.version_name} ({r.version_code})")
    print("portal_key_present:", r.portal_key_present)
    print("keys:", r.keys)
    print("builds:", r.builds)
    for n in r.notes:
        print("-", n)

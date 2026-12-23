"""Extracción sobre un APK sintético: dex con literal hex48 y patrón apkVer."""
import os
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from extraer_candidatos import extract_from_apk, parse_manifest  # noqa: E402

KEY = "e9c7f6e7cf5bfdddb57bfe1f6dfffc6dfdbf777e3adfae1b"


def _make_apk(path):
    dex = (b"dex\n035\x00" + b"\x00" * 32 +
           b'addHeader\x00apkVer\x0060291\x00' +
           KEY.encode() + b"\x00" + b"f" * 48 + b"\x00")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("classes.dex", dex)
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")  # vacío: sin pool


def test_scan_dex(tmp_path):
    apk = tmp_path / "fake.apk"
    _make_apk(str(apk))
    ex = extract_from_apk(str(apk))
    assert KEY in ex.keys
    assert "60291" in ex.builds


def _axml_manifest() -> bytes:
    """AXML mínimo (UTF-16) con manifest/package/versionCode + meta-data."""
    import struct
    strings = ["manifest", "package", "com.android.mgstv", "versionCode", "49903",
               "meta-data", "name", "PORTAL_KEY", "value", "568e194f-d170-4369-96e8-4a457f641880"]
    encoded = []
    for s in strings:
        b = s.encode("utf-16-le")
        encoded.append(struct.pack("<H", len(s)) + b + b"\x00\x00")
    strings_start = 28 + 4 * len(strings)
    offsets, pos = [], strings_start
    for e in encoded:
        offsets.append(pos - strings_start)
        pos += len(e)
    pool_body = b"".join(encoded)
    pool_size = strings_start + len(pool_body)
    pool = struct.pack("<HHIIIIII", 0x0001, 28, pool_size, len(strings), 0, 0, strings_start, 0)
    pool += b"".join(struct.pack("<I", o) for o in offsets) + pool_body

    def attr(name_i, raw_i, dtype, data):
        return struct.pack("<IIIHBBI", 0xFFFFFFFF, name_i, raw_i, 8, 0, dtype, data)

    def start_elem(name_i, attrs):
        body = struct.pack("<II", 0, 0xFFFFFFFF)                     # line, comment
        body += struct.pack("<IIHHH", 0xFFFFFFFF, name_i, 20, 20, len(attrs))  # ns, name, start/size/count
        body += struct.pack("<HHH", 0, 0, 0)                          # id/class/style
        body += b"".join(attrs)
        return struct.pack("<HHI", 0x0102, 16, 8 + len(body)) + body

    elems = (
        start_elem(0, [attr(1, 2, 0x03, 2), attr(3, 0xFFFFFFFF, 0x10, 49903)]) +
        start_elem(5, [attr(6, 7, 0x03, 7), attr(8, 9, 0x03, 9)])
    )
    total = 8 + len(pool) + len(elems)
    return struct.pack("<HHI", 0x0003, 8, total) + pool + elems


def test_parse_manifest_real_offsets():
    man = parse_manifest(_axml_manifest())
    assert man["package"] == "com.android.mgstv"
    assert man["versionCode"] == "49903"
    assert man["meta"]["PORTAL_KEY"] == "568e194f-d170-4369-96e8-4a457f641880"


def test_uuid_en_dex(tmp_path):
    """La clave runtime del framework (Mi Hogar) cuelga de una constante UUID."""
    from portal_crypto import derive_key
    uuid = "213f24ac-14b7-4c03-a209-383ead1b014f"
    apk = tmp_path / "uuid.apk"
    dex = b"dex\n035\x00" + b"\x00" * 32 + b"\x00" + uuid.encode() + b"\x00" + b"otra-cadena\x00"
    with zipfile.ZipFile(str(apk), "w") as zf:
        zf.writestr("classes.dex", dex)
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")
    ex = extract_from_apk(str(apk))
    assert derive_key(uuid).hex() in ex.keys
    assert any("UUID" in n for n in ex.notes)


def test_mihogar_changed():
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
    from actualizar_perfil import mihogar_changed
    base = {"etag": '"a"', "last_modified": "Fri, 11 Dec 2026", "length": 100, "final_url": "https://x/y.apk"}
    assert not mihogar_changed(base, dict(base))
    assert mihogar_changed(base, {**base, "etag": '"b"'})
    assert mihogar_changed(base, {**base, "length": 101})
    # Campo ausente en la huella guardada = no se puede afirmar cambio por ahí.
    assert not mihogar_changed({"etag": '"a"'}, {"etag": '"a"', "length": 5})


def test_mihogar_key_from_salt_in_dex():
    """Test que el extractor encuentra el salt Mi Hogar en el dex y lo deriva."""
    from portal_crypto import derive_key
    from extraer_candidatos import extract_from_apk
    import tempfile, os, zipfile
    salt = "213f24ac-14b7-4c03-a209-383ead1b014f"
    expected_key = derive_key(salt).hex()
    apk = tempfile.mktemp(suffix=".apk")
    try:
        dex = (b"dex\n035\x00" + b"\x00" * 32 +
               salt.encode() + b"\x00" + b"f" * 48 + b"\x00")
        with zipfile.ZipFile(apk, "w") as zf:
            zf.writestr("classes.dex", dex)
            zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")
        ex = extract_from_apk(apk)
        assert expected_key in ex.keys, f"Expected {expected_key} in {ex.keys}"
        assert any("Mi Hogar" in n for n in ex.notes), f"Expected Mi Hogar note in {ex.notes}"
    finally:
        os.unlink(apk)


def test_no_material(tmp_path):
    apk = tmp_path / "packed.apk"
    with zipfile.ZipFile(str(apk), "w") as zf:
        zf.writestr("classes.dex", b"dex cifrado sin literales 1234")
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")
    ex = extract_from_apk(str(apk))
    assert ex.keys == []
    assert ex.notes  # explica el caso B


def test_no_material(tmp_path):
    apk = tmp_path / "packed.apk"
    with zipfile.ZipFile(str(apk), "w") as zf:
        zf.writestr("classes.dex", b"dex cifrado sin literales 1234")
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")
    ex = extract_from_apk(str(apk))
    assert ex.keys == []
    assert ex.notes  # explica el caso B

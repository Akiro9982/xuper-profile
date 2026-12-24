"""Tests del respaldo local con la fuente webOS (sin --confiar-fuente)."""
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from webos_source import WebosSourceError, extract_webos_data  # noqa: E402
from portal_client import PortalError  # noqa: E402
from test_avisar_plugin import HOSTS, KEY, make_magis  # noqa: E402
from test_webos_source import BASE_PROFILE, _run_main  # noqa: E402

HUELLA = {"etag": '"a"', "last_modified": "Sat, 01 Dec 2026", "length": 100,
          "final_url": "https://mitvhogar.com/tvp/ultima.apk"}


def _write_files(tmp_path, profile):
    p = tmp_path / "profile.json"
    p.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    s = tmp_path / "state.json"
    s.write_text(json.dumps({"market": {}, "mihogar": {**HUELLA, "status": "verificado"}},
                            indent=2), encoding="utf-8")
    return p, s


def _old_profile():
    p = dict(BASE_PROFILE)
    p["hosts"] = HOSTS[:2]
    return p


def _patch_fuente_ok(monkeypatch, ap, data=None):
    data = data if data is not None else extract_webos_data(make_magis())
    monkeypatch.setattr(ap, "fetch_webos_data",
                        lambda url=ap.WEBOS_RAW_URL, timeout=30: data)
    return data


def _patch_portal_ok(monkeypatch, ap, calls=None):
    calls = calls if calls is not None else {}

    def fake_probe(self):
        calls.setdefault("probes", []).append(self.c.portal_key)
        return True

    def fake_full(self, *a, **kw):
        calls.setdefault("chains", []).append(self.c.portal_key)
        return {"channels": 1000, "portalCode": "masnew"}

    monkeypatch.setattr(ap.PortalClient, "config_get_ok", fake_probe)
    monkeypatch.setattr(ap.PortalClient, "verify_full", fake_full)
    return calls


def test_mihogar_sin_cambios_usa_respaldo_y_publica(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    monkeypatch.setattr(ap, "mihogar_probe", lambda url: dict(HUELLA))
    _patch_fuente_ok(monkeypatch, ap)
    calls = _patch_portal_ok(monkeypatch, ap)

    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "mihogar"])
    assert rc == 0
    assert calls["probes"] == [KEY] and calls["chains"] == [KEY]
    saved = json.loads(profile.read_text(encoding="utf-8"))
    assert saved["hosts"] == HOSTS
    assert saved["portalKey"] == KEY
    assert "respaldo local webOS" in saved["note"]
    out = capsys.readouterr().out
    assert "webOS respaldo" in out and "portal validó" in out


def test_mihogar_sin_cambios_respaldo_sin_material_no_sondea(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, BASE_PROFILE)
    before = profile.read_text(encoding="utf-8")
    monkeypatch.setattr(ap, "mihogar_probe", lambda url: dict(HUELLA))
    _patch_fuente_ok(monkeypatch, ap)
    monkeypatch.setattr(ap.PortalClient, "config_get_ok",
                        lambda self: (_ for _ in ()).throw(AssertionError("no sondear")))
    monkeypatch.setattr(ap.PortalClient, "verify_full",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no sondear")))

    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "mihogar"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "no aporta clave, build ni hosts nuevos" in out
    assert "Sin cambios en Mi Hogar" in out


def test_auto_fallback_market_sin_cambios_usa_respaldo(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    monkeypatch.setattr(ap, "mihogar_probe", lambda url: dict(HUELLA))
    monkeypatch.setattr(ap, "acquire_market", lambda st, args, tmp: None)
    _patch_fuente_ok(monkeypatch, ap)
    calls = _patch_portal_ok(monkeypatch, ap)

    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "auto", "--fallback-market"])
    assert rc == 0
    assert calls["probes"] == [KEY]
    saved = json.loads(profile.read_text(encoding="utf-8"))
    assert saved["hosts"] == HOSTS
    out = capsys.readouterr().out
    assert "probando market" in out and "webOS respaldo" in out


def test_respaldo_dry_run_no_escribe(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    before = profile.read_text(encoding="utf-8")
    monkeypatch.setattr(ap, "mihogar_probe", lambda url: dict(HUELLA))
    _patch_fuente_ok(monkeypatch, ap)
    _patch_portal_ok(monkeypatch, ap)

    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "mihogar", "--dry-run"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "--dry-run: no se escribe profile.json" in out


def test_respaldo_fuente_falla_no_rompe_flujo(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    before = profile.read_text(encoding="utf-8")
    monkeypatch.setattr(ap, "mihogar_probe", lambda url: dict(HUELLA))

    def boom(url=ap.WEBOS_RAW_URL, timeout=30):
        raise WebosSourceError("no se pudo obtener magis.js (sin red)")

    monkeypatch.setattr(ap, "fetch_webos_data", boom)
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "mihogar"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "webOS respaldo: no disponible" in out
    assert "Sin cambios en Mi Hogar" in out

    # Igual con auto --fallback-market y market sin cambios.
    monkeypatch.setattr(ap, "acquire_market", lambda st, args, tmp: None)
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "auto", "--fallback-market"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "webOS respaldo: no disponible" in out
    assert "Sin cambios en Mi Hogar ni en market" in out


def test_respaldo_portal_no_valida_no_publica(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    before = profile.read_text(encoding="utf-8")
    monkeypatch.setattr(ap, "mihogar_probe", lambda url: dict(HUELLA))
    _patch_fuente_ok(monkeypatch, ap)
    monkeypatch.setattr(ap.PortalClient, "config_get_ok", lambda self: False)

    def fail_full(self, *a, **kw):
        raise PortalError("portal200001", "retirada")

    monkeypatch.setattr(ap.PortalClient, "verify_full", fail_full)
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "mihogar"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "el portal no validó el candidato" in out


def _make_apk(tmp_path):
    apk = tmp_path / "known.apk"
    dex = b"dex\n035\x00" + b"\x00" * 32 + KEY.encode() + b"\x00"
    with zipfile.ZipFile(str(apk), "w") as zf:
        zf.writestr("classes.dex", dex)
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")
    return apk


def test_apk_sin_material_nuevo_usa_respaldo(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    apk = _make_apk(tmp_path)
    _patch_fuente_ok(monkeypatch, ap)
    calls = _patch_portal_ok(monkeypatch, ap)
    rc = _run_main(ap, monkeypatch, ["--apk", str(apk), "--profile", str(profile),
                                     "--state", str(state)])
    assert rc == 0
    assert calls["probes"] == [KEY]
    saved = json.loads(profile.read_text(encoding="utf-8"))
    assert saved["hosts"] == HOSTS
    out = capsys.readouterr().out
    assert "APK sin material nuevo; probando el respaldo" in out


def test_apk_sin_material_y_fuente_falla_devuelve_dos(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile, state = _write_files(tmp_path, _old_profile())
    before = profile.read_text(encoding="utf-8")
    apk = _make_apk(tmp_path)

    def boom(url=ap.WEBOS_RAW_URL, timeout=30):
        raise WebosSourceError("magis.js incompleto: falta PORTAL_CODE")

    monkeypatch.setattr(ap, "fetch_webos_data", boom)
    rc = _run_main(ap, monkeypatch, ["--apk", str(apk), "--profile", str(profile),
                                     "--state", str(state)])
    assert rc == 2
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "APK sin material nuevo" in out and "webOS respaldo: no disponible" in out

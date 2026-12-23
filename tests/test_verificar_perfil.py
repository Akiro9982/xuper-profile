"""Tests de verificar_perfil.py: cabeceras obligatorias, XuperConfig y sin OK silencioso."""
import json
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import portal_client as pc  # noqa: E402
import verificar_perfil as vp  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
PROFILE = os.path.join(ROOT, "profile.json")


def _perfil() -> dict:
    with open(PROFILE, encoding="utf-8") as f:
        return json.load(f)


def _fake_portal(monkeypatch) -> None:
    """Simula el portal: la cadena completa hace peticiones reales al wrapper auditado."""
    def fake_http(method, url, headers, body=None, timeout=30):
        if url.endswith("/config/get"):
            return 200, b'{"code":"200"}', {}
        return 200, b"{}", {}

    monkeypatch.setattr(pc, "_http_full", fake_http)

    def fake_verify(self, min_channels=500, check_stream=True):
        pc._http_full("POST", f"https://{self.c.hosts[0]}/api/portalCore/v3/snToken",
                      self.c.headers(), b"{}")
        if check_stream:
            pc._http_full("GET", "http://cdn.example/live/x.m3u8", {}, None)
            return {"portalCode": "masnew", "channels": 1034, "cdns": 8, "stream": True}
        return {"portalCode": "masnew", "channels": 1034, "cdns": 8}

    monkeypatch.setattr(pc.PortalClient, "verify_full", fake_verify)


def _run(monkeypatch, argv, published=None) -> int:
    pub = published if published is not None else _perfil()
    monkeypatch.setattr(vp, "load_url", lambda url: json.loads(json.dumps(pub)))
    return vp.main(argv)


def test_perfil_actual_pasa(monkeypatch, capsys):
    _fake_portal(monkeypatch)
    code = _run(monkeypatch, ["--profile", PROFILE, "--spacing", "0"])
    out = capsys.readouterr().out
    assert code == 0
    assert "RESULTADO: OK" in out
    for nombre in (
        "cabeceras obligatorias del portal",
        "perfil coincide con XuperConfig de la app",
        "perfil publicado coincide con XuperConfig",
        "cadena completa contra el portal",
        "stream /live/<playCode>.m3u8",
        "cabeceras en peticiones reales",
    ):
        assert any(line.startswith("OK:") and nombre in line for line in out.splitlines()), nombre
    assert "FALLO" not in out


@pytest.mark.parametrize("cabecera", ["X-Request-Trace", "X-Client-Meta"])
def test_falta_cabecera_falla(monkeypatch, capsys, cabecera):
    _fake_portal(monkeypatch)
    orig = pc.Candidate.headers

    def sin_cabecera(self, apk_ver=None):
        h = orig(self, apk_ver)
        h.pop(cabecera, None)
        return h

    monkeypatch.setattr(pc.Candidate, "headers", sin_cabecera)
    code = _run(monkeypatch, ["--profile", PROFILE, "--spacing", "0"])
    out = capsys.readouterr().out
    assert code == 1
    assert "FALLO: cabeceras obligatorias del portal" in out
    assert cabecera in out
    assert "RESULTADO: OK" not in out


def test_traza_repetida_falla(monkeypatch):
    cand = pc.Candidate.from_profile(_perfil())
    fijos = {
        "X-Request-Trace": str(uuid.uuid4()),
        "X-Client-Meta": "",
    }
    import hashlib
    fijos["X-Client-Meta"] = hashlib.md5(
        (fijos["X-Request-Trace"] + pc.CLIENT_META_SALT).encode()).hexdigest()
    monkeypatch.setattr(pc.Candidate, "headers", lambda self, apk_ver=None: dict(fijos))
    errores = vp.comprobar_cabeceras(cand)
    assert any("se repite" in e for e in errores)


def test_meta_incorrecta_falla_directo():
    headers = {
        "apk": "com.android.msandroid",
        "apkVer": "49920",
        "X-Request-Trace": str(uuid.uuid4()),
        "X-Client-Meta": "0" * 32,
    }
    errores = vp.validar_cabeceras(headers)
    assert any("X-Client-Meta" in e for e in errores)


def test_perfil_no_coincide_con_xuperconfig_falla(tmp_path, monkeypatch, capsys):
    _fake_portal(monkeypatch)
    perfil = _perfil()
    perfil["apkVer"] = "43404"
    perfil["apkVersion"] = "49902"
    perfil["appId"] = "com.msandroid.mobile"
    perfil["hosts"] = ["brkhzs.udigkkrc.com"]
    perfil["portalKey"] = "e7af1ed7de1ffddd7bd3fe37ebdffde9ef3fe1ae39edfeb8"
    perfil["registrationKey"] = perfil["portalKey"]
    p = tmp_path / "profile.json"
    p.write_text(json.dumps(perfil), encoding="utf-8")
    code = _run(monkeypatch, ["--profile", str(p), "--spacing", "0"])
    out = capsys.readouterr().out
    assert code == 1
    assert "FALLO: perfil coincide con XuperConfig de la app" in out
    assert "apkVer" in out and "43404" in out
    assert "RESULTADO: OK" not in out


def test_publicado_no_coincide_falla(monkeypatch, capsys):
    _fake_portal(monkeypatch)
    viejo = _perfil()
    viejo["portalKey"] = "e7af1ed7de1ffddd7bd3fe37ebdffde9ef3fe1ae39edfeb8"
    viejo["registrationKey"] = viejo["portalKey"]
    viejo["portalKeys"] = []
    code = _run(monkeypatch, ["--profile", PROFILE, "--spacing", "0"], published=viejo)
    out = capsys.readouterr().out
    assert code == 1
    assert "FALLO: perfil publicado coincide con XuperConfig" in out
    assert "RESULTADO: OK" not in out


def test_no_dice_ok_si_se_omite_stream(monkeypatch, capsys):
    _fake_portal(monkeypatch)
    code = _run(monkeypatch, ["--profile", PROFILE, "--spacing", "0", "--no-stream"])
    out = capsys.readouterr().out
    assert code == 2
    assert "FALLO (omitida): stream /live/<playCode>.m3u8" in out
    assert "RESULTADO: INCOMPLETO" in out
    assert "RESULTADO: OK" not in out


def test_fast_no_dice_ok(monkeypatch, capsys):
    _fake_portal(monkeypatch)
    code = _run(monkeypatch, ["--profile", PROFILE, "--spacing", "0", "--fast"])
    out = capsys.readouterr().out
    assert code == 2
    assert "OK: sonda config/get" in out
    assert "FALLO (omitida): cadena completa contra el portal" in out
    assert "RESULTADO: OK" not in out


def test_verbose_imprime_detalle(monkeypatch, capsys):
    _fake_portal(monkeypatch)
    code = _run(monkeypatch, ["--profile", PROFILE, "--spacing", "0", "--verbose"])
    out = capsys.readouterr().out
    assert code == 0
    assert "verbose:" in out

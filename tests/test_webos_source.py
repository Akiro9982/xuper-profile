"""Tests del helper compartido scripts/webos_source.py y del modo --confiar-fuente."""
import json
import os
import sys
import urllib.error

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from webos_source import (  # noqa: E402
    EXPECTED_HOSTS, WEBOS_RAW_URL, WebosSourceError, extract_webos_data,
    fetch_webos_data,
)
from test_avisar_plugin import HOSTS, KEY, make_magis  # noqa: E402

BASE_PROFILE = {
    "apkVer": "49920", "apkVersion": "49920", "portalKey": KEY,
    "reserve1": "583442714b345572434a4d5769637461545a735936413d3d",
    "appId": "com.android.msandroid",
    "spkgVer": "2024-12-06 10:43:45_33_13_",
    "sysVersion": "2024-12-06 10:43:45_33_13_",
    "hosts": HOSTS, "registrationHost": "brkhzs.udigkkrc.com",
    "registrationKey": KEY, "portalKeys": [],
    "candidates": [],
    "note": "perfil verificado ... portalCode masnew.",
}


def test_extract_magis_valido():
    data = extract_webos_data(make_magis())
    assert len(data["hosts"]) == EXPECTED_HOSTS == 10
    assert data["portal_code"] == "masnew"
    assert data["app_id"] == "com.android.msandroid"
    assert data["apk_version"] == "49920"
    assert data["client_meta_salt"] == "213f24ac-14b7-4c03-a209-383ead1b014f"
    assert data["portal_key"] == KEY


def test_extract_magis_incompleto_aborta():
    with pytest.raises(WebosSourceError) as exc:
        extract_webos_data(make_magis(portal_key=""))
    assert "KEY_HEX" in str(exc.value)


def test_extract_magis_9_hosts_aborta():
    with pytest.raises(WebosSourceError) as exc:
        extract_webos_data(make_magis(hosts=HOSTS[:9]))
    assert "10" in str(exc.value)


def test_extract_magis_otro_host_y_build_detecta_cambio():
    other = list(HOSTS)
    other[0] = "otro.host.example"
    with pytest.raises(WebosSourceError):
        extract_webos_data(make_magis(hosts=other, apk_version="49930"))
    with pytest.raises(WebosSourceError) as exc:
        extract_webos_data(make_magis(apk_version="49930"))
    assert "APK_VERSION" in str(exc.value)


def test_extract_magis_portal_code_sal_app_cambian_aborta():
    for kw in ({"portal_code": "otro"}, {"salt": "otra-sal"},
               {"app_id": "com.otro.app"}):
        with pytest.raises(WebosSourceError):
            extract_webos_data(make_magis(**kw))


def test_fuente_real_raw_url():
    try:
        data = fetch_webos_data(WEBOS_RAW_URL)
    except WebosSourceError as e:
        if isinstance(e.__cause__, (urllib.error.URLError, OSError)):
            pytest.skip(f"sin red: {e}")
        raise
    assert len(data["hosts"]) == 10
    assert data["portal_code"] == "masnew"
    assert data["app_id"] == "com.android.msandroid"
    assert data["apk_version"] == "49920"
    assert data["client_meta_salt"] == "213f24ac-14b7-4c03-a209-383ead1b014f"


def _run_main(ap, monkeypatch, argv):
    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["actualizar_perfil.py"] + argv)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return ap.main()


def test_confiar_fuente_solo_valido_con_webos(tmp_path, monkeypatch):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(BASE_PROFILE), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "mihogar", "--confiar-fuente"])
    assert rc == 2
    assert json.loads(profile.read_text(encoding="utf-8")) == BASE_PROFILE


def test_confiar_fuente_dry_run_no_escribe(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    changed = dict(BASE_PROFILE)
    changed["hosts"] = HOSTS[:2]
    profile.write_text(json.dumps(changed), encoding="utf-8")
    before = profile.read_text(encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(ap, "fetch_webos_data",
                        lambda url=ap.WEBOS_RAW_URL, timeout=30: extract_webos_data(make_magis()))
    monkeypatch.setattr(ap.PortalClient, "verify_full",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no sondear")))
    monkeypatch.setattr(ap.PortalClient, "config_get_ok",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no sondear")))

    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "webos", "--confiar-fuente", "--dry-run"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == before
    out = capsys.readouterr().out
    assert "--dry-run" in out and "magis.js" in out


def test_confiar_fuente_escribe_y_sin_cambios_no_reescribe(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    changed = dict(BASE_PROFILE)
    changed["hosts"] = HOSTS[:2]
    changed["apkVer"] = "49000"
    changed["apkVersion"] = "49000"
    profile.write_text(json.dumps(changed), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(ap, "fetch_webos_data",
                        lambda url=ap.WEBOS_RAW_URL, timeout=30: extract_webos_data(make_magis()))
    monkeypatch.setattr(ap.PortalClient, "verify_full",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no sondear")))
    monkeypatch.setattr(ap.PortalClient, "config_get_ok",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no sondear")))

    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "webos", "--confiar-fuente"])
    assert rc == 0
    saved = json.loads(profile.read_text(encoding="utf-8"))
    assert saved["apkVer"] == "49920" and saved["hosts"] == HOSTS
    assert saved["appId"] == "com.android.msandroid"
    assert saved["portalCode"] if "portalCode" in saved else True
    assert "portalCode masnew" in saved["note"]
    assert "confiar-fuente" in saved["note"]
    assert "liveColumnId" not in saved
    assert set(saved) >= {"apkVer", "apkVersion", "portalKey", "reserve1", "appId",
                          "spkgVer", "sysVersion", "hosts", "registrationHost",
                          "registrationKey", "note", "portalKeys", "candidates"}
    assert saved["registrationHost"] == "brkhzs.udigkkrc.com"
    assert saved["candidates"][0]["apkVer"] == "49000"
    out = capsys.readouterr().out
    assert "magis.js" in out

    # Segunda corrida sin cambios: no reescribe el archivo.
    text_before = profile.read_text(encoding="utf-8")
    mtime_before = profile.stat().st_mtime_ns
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "webos", "--confiar-fuente"])
    assert rc == 0
    assert profile.read_text(encoding="utf-8") == text_before
    assert profile.stat().st_mtime_ns == mtime_before
    assert "sin cambios" in capsys.readouterr().out


def test_webos_sin_confiar_verifica_contra_portal(tmp_path, monkeypatch):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(BASE_PROFILE), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(ap, "fetch_webos_data",
                        lambda url=ap.WEBOS_RAW_URL, timeout=30: extract_webos_data(make_magis()))
    probes, chains = [], []

    def fake_probe(self):
        probes.append(self.c.portal_key)
        return True

    def fake_full(self, *a, **kw):
        chains.append(self.c.portal_key)
        return {"channels": 1000, "portalCode": "masnew"}

    monkeypatch.setattr(ap.PortalClient, "config_get_ok", fake_probe)
    monkeypatch.setattr(ap.PortalClient, "verify_full", fake_full)
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "webos", "--dry-run"])
    assert rc == 0
    assert probes == [KEY] and chains == [KEY]


def test_fuente_invalida_no_toca_profile(tmp_path, monkeypatch):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(BASE_PROFILE), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")

    def boom(url=ap.WEBOS_RAW_URL, timeout=30):
        raise WebosSourceError("magis.js incompleto: falta PORTAL_CODE")

    monkeypatch.setattr(ap, "fetch_webos_data", boom)
    rc = _run_main(ap, monkeypatch, ["--profile", str(profile), "--state", str(state),
                                     "--source", "webos", "--confiar-fuente"])
    assert rc == 1
    assert json.loads(profile.read_text(encoding="utf-8")) == BASE_PROFILE

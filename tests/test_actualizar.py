"""Tests de la lógica de mejora: clasificación de errores, reintentos, blacklist y estado."""
import argparse
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from actualizar_perfil import (  # noqa: E402
    add_retired_keys, build_candidates, error_info, has_new_material,
    known_keys_from_profile, record_state,
)
from portal_client import Candidate, PortalClient, PortalError  # noqa: E402

BASE_KEY = "e7af1ed7de1ffddd7bd3fe37ebdffde9ef3fe1ae39edfeb8"
OLD_KEY = "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b"
BASE = {
    "apkVer": "43404", "apkVersion": "49902", "portalKey": BASE_KEY,
    "appId": "com.android.msandroid",
    "spkgVer": "2026-11-18 18:04:33_35_15_6.1.90-perf+",
    "sysVersion": "2026-11-18 18:04:33_35_15_6.1.90-perf+",
    "hosts": ["brkhzs.udigkkrc.com", "fuxok.nguvmqhpk.com"],
    "registrationHost": "brkhzs.udigkkrc.com", "registrationKey": BASE_KEY,
    "candidates": [{"portalKey": OLD_KEY}],
}


def test_error_classification():
    retired = PortalError("portal200001", "版本已停止使用")
    assert retired.retired and not retired.transient
    region = PortalError("portal100024", "所在区域为黑名单")
    assert region.transient and not region.retired
    assert PortalError("503", "HTTP 503").transient
    assert PortalError("429", "HTTP 429").transient
    assert PortalError("400", "HTTP 400").transient is False
    assert PortalError("red", "timeout", transient=True).transient


def test_known_keys_and_new_material():
    known = known_keys_from_profile(BASE)
    assert BASE_KEY in known and OLD_KEY in known
    assert has_new_material([BASE_KEY, OLD_KEY], known) == (False, [])
    new = "a" * 48
    ok, keys = has_new_material([BASE_KEY, new], known)
    assert ok and keys == [new]


def test_build_candidates_skips_retired_and_dedups():
    cands = build_candidates(BASE, [BASE_KEY, OLD_KEY], ["43404", "49920"],
                             retired={OLD_KEY})
    assert all(c.portal_key != OLD_KEY for c in cands)
    # El primero es el perfil vigente tal cual.
    assert cands[0].portal_key == BASE_KEY and cands[0].apk_ver == "43404"
    assert cands[0].apk_version == "49902"
    sigs = [(c.app_id, c.apk_ver, c.apk_version, c.portal_key, c.registration_host,
             tuple(c.hosts)) for c in cands]
    assert len(sigs) == len(set(sigs))


def test_error_info_format_has_all_fields():
    cand = Candidate(apk_ver="43404", apk_version="49902", portal_key=BASE_KEY,
                     hosts=["brkhzs.udigkkrc.com"])
    info = error_info(cand, PortalError("portal100024", "黑名单"))
    text = __import__("actualizar_perfil").format_info(info)
    assert "apkVer=43404" in text and "apkVersion=49902" in text
    assert "brkhzs.udigkkrc.com" in text and "[pasajera]" in text


def test_verify_full_retries_then_tries_next_host(monkeypatch):
    cand = Candidate(apk_ver="43404", portal_key=BASE_KEY,
                     hosts=["h1.example", "h2.example"])
    calls = []
    client = PortalClient(cand, spacing=0, log=lambda *_: None)

    def fake_once(min_channels=500, check_stream=True):
        calls.append(client._data_host)
        raise PortalError("portal100024", "región")

    monkeypatch.setattr(client, "_verify_once", fake_once)
    with pytest.raises(PortalError) as exc:
        client.verify_full(retries=2, retry_wait=0)
    assert exc.value.code == "portal100024"
    assert calls == ["h1.example", "h1.example", "h2.example", "h2.example"]


def test_verify_full_does_not_retry_retired(monkeypatch):
    cand = Candidate(apk_ver="43404", portal_key=BASE_KEY, hosts=["h1.example"])
    client = PortalClient(cand, spacing=0, log=lambda *_: None)
    calls = []

    def fake_once(min_channels=500, check_stream=True):
        calls.append(1)
        raise PortalError("portal200001", "retirada")

    monkeypatch.setattr(client, "_verify_once", fake_once)
    with pytest.raises(PortalError) as exc:
        client.verify_full(retries=3, retry_wait=0)
    assert exc.value.code == "portal200001"
    assert len(calls) == 1


def test_verify_full_recovers_after_transient(monkeypatch):
    cand = Candidate(apk_ver="43404", portal_key=BASE_KEY, hosts=["h1.example"])
    client = PortalClient(cand, spacing=0, log=lambda *_: None)
    calls = []

    def fake_once(min_channels=500, check_stream=True):
        calls.append(1)
        if len(calls) == 1:
            raise PortalError("portal100024", "región")
        return {"channels": 1000}

    monkeypatch.setattr(client, "_verify_once", fake_once)
    assert client.verify_full(retries=2, retry_wait=0)["channels"] == 1000
    assert len(calls) == 2


def test_retired_keys_blacklist_and_pending_state(tmp_path):
    state = {"market": {}, "retiredKeys": [],
             "mihogar": {"md5": "old", "status": "verificado"}}
    assert add_retired_keys(state, [{"kind": "retirada", "portal_key": OLD_KEY}])
    assert state["retiredKeys"] == [OLD_KEY]
    assert not add_retired_keys(state, [{"kind": "retirada", "portal_key": OLD_KEY}])

    st = tmp_path / "state.json"
    st.write_text("{}", encoding="utf-8")
    args = argparse.Namespace(dry_run=False, state=str(st))
    new_entry = {"md5": "new", "etag": "e2"}
    record_state(state, args, None, new_entry, "pendiente_reintento", advance=False)
    saved = json.loads(st.read_text(encoding="utf-8"))
    assert saved["mihogar"]["md5"] == "old"  # la línea base no avanza
    assert saved["mihogarPending"]["md5"] == "new"
    record_state(state, args, None, new_entry, "verificado", advance=True)
    saved = json.loads(st.read_text(encoding="utf-8"))
    assert saved["mihogar"]["md5"] == "new"
    assert saved["mihogar"]["status"] == "verificado"
    assert "mihogarPending" not in saved


def test_main_reports_no_new_material_without_probing(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(BASE), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"market": {}}), encoding="utf-8")
    apk = tmp_path / "packed.apk"
    dex = b"dex\n035\x00" + b"\x00" * 32 + BASE_KEY.encode() + b"\x00"
    with zipfile.ZipFile(str(apk), "w") as zf:
        zf.writestr("classes.dex", dex)
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00\x00\x00")

    monkeypatch.setattr(sys, "argv", ["actualizar_perfil.py", "--apk", str(apk),
                                      "--profile", str(profile), "--state", str(state)])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert ap.main() == 2
    out = capsys.readouterr().out
    assert "APK sin material nuevo" in out
    assert "config/get" not in out

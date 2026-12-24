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
    known_keys_from_profile, record_state, verify_candidates, verify_incumbent,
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


def _cand(key, build="43404"):
    return Candidate(apk_ver=build, portal_key=key, hosts=["h1.example"])


def test_verify_candidates_stops_after_first_full_ok(monkeypatch):
    cands = [_cand(BASE_KEY), _cand(OLD_KEY), _cand("c" * 48)]
    probes, chains = [], []

    def fake_probe(self):
        probes.append(self.c.portal_key)
        return True

    def fake_full(self, *a, **kw):
        chains.append(self.c.portal_key)
        return {"channels": 1000}

    monkeypatch.setattr(PortalClient, "config_get_ok", fake_probe)
    monkeypatch.setattr(PortalClient, "verify_full", fake_full)
    winner, res, errors, infos = verify_candidates(cands)
    assert winner.portal_key == BASE_KEY and res["channels"] == 1000
    assert probes == [BASE_KEY] and chains == [BASE_KEY]
    assert errors == [] and infos == []


def test_verify_candidates_continues_after_full_failure(monkeypatch):
    cands = [_cand(BASE_KEY), _cand(OLD_KEY), _cand("c" * 48)]
    probes, chains = [], []

    def fake_probe(self):
        probes.append(self.c.portal_key)
        return True

    def fake_full(self, *a, **kw):
        chains.append(self.c.portal_key)
        if self.c.portal_key == BASE_KEY:
            raise PortalError("portal200001", "retirada")
        return {"channels": 1000}

    monkeypatch.setattr(PortalClient, "config_get_ok", fake_probe)
    monkeypatch.setattr(PortalClient, "verify_full", fake_full)
    winner, res, errors, infos = verify_candidates(cands)
    assert winner.portal_key == OLD_KEY
    assert probes == [BASE_KEY, OLD_KEY]
    assert chains == [BASE_KEY, OLD_KEY]
    assert len(infos) == 1 and infos[0]["kind"] == "retirada"


def test_verify_candidates_fallback_first_three_without_config_get(monkeypatch):
    cands = [_cand(BASE_KEY), _cand(OLD_KEY), _cand("c" * 48), _cand("d" * 48)]
    chains = []

    def fake_full(self, *a, **kw):
        chains.append(self.c.portal_key)
        raise PortalError("portal200001", "retirada")

    monkeypatch.setattr(PortalClient, "config_get_ok", lambda self: False)
    monkeypatch.setattr(PortalClient, "verify_full", fake_full)
    winner, res, errors, infos = verify_candidates(cands)
    assert winner is None
    assert chains == [BASE_KEY, OLD_KEY, "c" * 48]
    assert len(infos) == 3


def test_verify_incumbent_reuses_cached_result(monkeypatch):
    from actualizar_perfil import cand_sig
    cand = Candidate.from_profile(BASE)
    cache = {cand_sig(cand): (False, PortalError("portal100024", "región"))}

    def boom(self, *a, **kw):
        raise AssertionError("no debe repetir la cadena")

    monkeypatch.setattr(PortalClient, "verify_full", boom)
    ok, base_cand, err = verify_incumbent(BASE, cache=cache)
    assert not ok and err.code == "portal100024"


def test_verify_full_honors_retry_after(monkeypatch):
    import portal_client as pc
    cand = Candidate(apk_ver="43404", portal_key=BASE_KEY, hosts=["h1.example"])
    client = PortalClient(cand, spacing=0, log=lambda *_: None)
    calls, sleeps = [], []

    def fake_once(min_channels=500, check_stream=True):
        calls.append(1)
        if len(calls) == 1:
            raise PortalError("429", "HTTP 429", retry_after=7.0)
        return {"channels": 1000}

    monkeypatch.setattr(client, "_verify_once", fake_once)
    monkeypatch.setattr(pc.time, "sleep", lambda s: sleeps.append(s))
    assert client.verify_full(retries=2, retry_wait=1.0)["channels"] == 1000
    assert sleeps == [7.0]


def test_post_429_reads_retry_after_header(monkeypatch):
    import portal_client as pc
    cand = Candidate(apk_ver="43404", portal_key=BASE_KEY, hosts=["h1.example"])
    client = PortalClient(cand, spacing=0, log=lambda *_: None)
    monkeypatch.setattr(pc, "_http_full",
                        lambda *a, **kw: (429, b"", {"Retry-After": "12"}))
    with pytest.raises(PortalError) as exc:
        client._post("h1.example", "/api/portalCore/v8/active", "{}", BASE_KEY)
    assert exc.value.code == "429" and exc.value.transient
    assert exc.value.retry_after == 12.0


def test_pacing_is_shared_between_clients(monkeypatch):
    import portal_client as pc
    clock = [100.0]
    sleeps = []

    def fake_mono():
        return clock[0]

    def fake_sleep(s):
        sleeps.append(s)
        clock[0] += s

    monkeypatch.setattr(pc.time, "monotonic", fake_mono)
    monkeypatch.setattr(pc.time, "sleep", fake_sleep)
    monkeypatch.setattr(pc, "_LAST_REQUEST", 0.0)
    c1 = PortalClient(_cand(BASE_KEY), spacing=1.2, log=lambda *_: None)
    c2 = PortalClient(_cand(OLD_KEY), spacing=1.2, log=lambda *_: None)
    c1._wait()
    c2._wait()
    assert sleeps and abs(sleeps[-1] - 1.2) < 1e-6


def test_mihogar_head_failure_is_transient(tmp_path, monkeypatch, capsys):
    import actualizar_perfil as ap
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(BASE), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"market": {}}), encoding="utf-8")

    def boom(url):
        raise OSError("sin red")

    def no_webos(*a, **kw):
        raise ap.WebosSourceError("sin fuente")

    monkeypatch.setattr(ap, "mihogar_probe", boom)
    monkeypatch.setattr(ap, "fetch_webos_data", no_webos)
    monkeypatch.setattr(sys, "argv", ["actualizar_perfil.py", "--profile", str(profile),
                                      "--state", str(state), "--source", "mihogar"])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert ap.main() == 3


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

    def no_webos(*a, **kw):
        raise ap.WebosSourceError("sin fuente")

    monkeypatch.setattr(ap, "fetch_webos_data", no_webos)
    monkeypatch.setattr(sys, "argv", ["actualizar_perfil.py", "--apk", str(apk),
                                      "--profile", str(profile), "--state", str(state)])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert ap.main() == 2
    out = capsys.readouterr().out
    assert "APK sin material nuevo" in out
    assert "config/get" not in out

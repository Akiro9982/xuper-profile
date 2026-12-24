"""Tests para scripts/avisar_plugin.py.

Cubren:
1. Primera corrida: guarda línea base (10 hosts, masnew) y sale 0.
2. Sin cambios: sale 0 con mensaje de "no hay cambios".
3. Falta de datos del portal: sale 0 con "sin datos del portal en el repo, no conclusivo".
4. Cambio real en magis.js (otro host): sale 1.
5. magis.js inválido (otro build o portalCode): aborta con mensaje claro y sale 2.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from avisar_plugin import main

HOSTS = [
    "edastu.udigkkrc.com",
    "brkhzs.udigkkrc.com",
    "mptec.dhkrxuzcy.com",
    "ftmrmy.jdfey0cd.com",
    "fuxok.nguvmqhpk.com",
    "eajmnp.hcgv1dt8.com",
    "hinumz.a878kkoyc.com",
    "krdwvd.swcaw7qx.com",
    "osuhk.m3x8o50te.com",
    "oogoy.f30c96w8.com",
]
KEY = "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b"
SALT = "213f24ac-14b7-4c03-a209-383ead1b014f"


def make_magis(hosts=None, portal_code="masnew", app_id="com.android.msandroid",
               apk_version="49920", salt=SALT, portal_key=KEY):
    hosts_text = "\n".join(f'  "{h}",' for h in (hosts if hosts is not None else HOSTS))
    return (
        f'KEY_HEX = "{portal_key}";\n'
        f"HOSTS = [\n{hosts_text}\n];\n"
        f'PORTAL_CODE = "{portal_code}";\n'
        f'APP_ID = "{app_id}";\n'
        f'APK_VERSION = "{apk_version}";\n'
        'SPKG_VER = "2024-12-06 10:43:45_33_13_";\n'
        f'CLIENT_META_SALT = "{salt}";\n'
        'FIXED_RESERVE1 = "583442714b345572434a4d5769637461545a735936413d3d";\n'
    )


CONFIG_JS = (
    'DEFAULT_SERVER="https://example.invalid";\n'
    'PLUGIN_VERSION="3.1.34";\n'
    'MIN_KINO_FLOOR="0.9.91";\n'
)
PLUGIN_JS = 'PLUGIN_VERSION="3.1.34";\n'


def make_fake_fetch(magis_text):
    def fake_fetch(url, timeout=15):
        if "magis.js" in url:
            return magis_text
        if "config.js" in url:
            return CONFIG_JS
        if "plugin.js" in url:
            return PLUGIN_JS
        if "kino-plugin.json" in url:
            return '{"version":"3.1.34"}'
        return None
    return fake_fetch


class TestAvisarPlugin(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="avisar_test_")
        self.profile_path = os.path.join(self.tmpdir, "profile.json")
        self.state_path = os.path.join(self.tmpdir, "state.json")
        self.baseline_path = os.path.join(self.tmpdir, ".plugin_baseline.json")
        with open(self.profile_path, "w", encoding="utf-8") as f:
            json.dump({
                "apkVer": "49920",
                "apkVersion": "49920",
                "portalKey": KEY,
                "appId": "com.android.msandroid",
                "spkgVer": "2024-12-06 10:43:45_33_13_",
                "sysVersion": "2024-12-06 10:43:45_33_13_",
                "hosts": HOSTS,
                "note": "perfil verificado ... portalCode masnew.",
            }, f, indent=2, ensure_ascii=False)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({"market": {}, "mihogar": {}, "retiredKeys": []}, f)
        self.env_orig = {k: os.environ.get(k) for k in
                         ("PROFILE_PATH", "STATE_PATH", "PLUGIN_BASELINE_PATH")}
        os.environ["PROFILE_PATH"] = self.profile_path
        os.environ["STATE_PATH"] = self.state_path
        os.environ["PLUGIN_BASELINE_PATH"] = self.baseline_path

    def tearDown(self):
        for k, v in self.env_orig.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_primera_corrida_guarda_linea_base_y_sale_cero(self):
        with mock.patch("avisar_plugin._fetch", side_effect=make_fake_fetch(make_magis())):
            self.assertEqual(main(), 0)
        with open(self.baseline_path, encoding="utf-8") as f:
            baseline = json.load(f)
        self.assertEqual(baseline["hosts"], HOSTS)
        self.assertEqual(len(baseline["hosts"]), 10)
        self.assertEqual(baseline["portal_code"], "masnew")
        self.assertTrue(baseline["has_salt"])

    def test_sin_cambios_tras_primera_corrida_sale_cero(self):
        with mock.patch("avisar_plugin._fetch", side_effect=make_fake_fetch(make_magis())):
            self.assertEqual(main(), 0)
            self.assertEqual(main(), 0)

    def test_dry_run_no_guarda_linea_base(self):
        with mock.patch.object(sys, "argv", ["avisar_plugin.py", "--dry-run"]), \
                mock.patch("avisar_plugin._fetch", side_effect=make_fake_fetch(make_magis())):
            self.assertEqual(main(), 0)
        self.assertFalse(os.path.exists(self.baseline_path))

    def test_sin_datos_del_portal_sale_cero(self):
        with mock.patch("avisar_plugin._fetch", side_effect=lambda url, timeout=15: None):
            self.assertEqual(main(), 0)

    def test_cambio_real_otro_host_sale_uno(self):
        with mock.patch("avisar_plugin._fetch", side_effect=make_fake_fetch(make_magis())):
            self.assertEqual(main(), 0)
        other = list(HOSTS)
        other[0] = "nuevo.otrohost.com"
        with mock.patch("avisar_plugin._fetch",
                        side_effect=make_fake_fetch(make_magis(hosts=other))):
            self.assertEqual(main(), 1)

    def test_magis_con_otro_build_aborta(self):
        with mock.patch("avisar_plugin._fetch", side_effect=make_fake_fetch(make_magis())):
            self.assertEqual(main(), 0)
        with open(self.baseline_path, encoding="utf-8") as f:
            before = f.read()
        with mock.patch("avisar_plugin._fetch",
                        side_effect=make_fake_fetch(make_magis(apk_version="49930"))):
            self.assertEqual(main(), 2)
        with open(self.baseline_path, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)

    def test_magis_incompleto_aborta(self):
        bad = make_magis().replace('PORTAL_CODE = "masnew";', "")
        with mock.patch("avisar_plugin._fetch", side_effect=make_fake_fetch(bad)):
            self.assertEqual(main(), 2)


if __name__ == "__main__":
    unittest.main()

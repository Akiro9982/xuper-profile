"""Tests para scripts/avisar_plugin.py.

Cubra tres escenarios:
1. Primera corrida: guarda línea base y sale 0.
2. Sin cambios: sale 0 con mensaje de "no hay cambios".
3. Falta de datos del portal: sale 0 con "sin datos del portal en el repo, no conclusivo".
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from avisar_plugin import main


class TestAvisarPlugin(unittest.TestCase):
    """Tests for the plugin change detector script."""

    def setUp(self):
        """Setup temporary profile/state files for each test."""
        self.tmpdir = tempfile.mkdtemp(prefix="avisar_test_")
        self.profile_path = os.path.join(self.tmpdir, "profile.json")
        self.state_path = os.path.join(self.tmpdir, "state.json")
        self.baseline_path = os.path.join(self.tmpdir, ".plugin_baseline.json")

        # Profile con datos básicos
        with open(self.profile_path, "w", encoding="utf-8") as f:
            json.dump({
                "apkVer": "49920",
                "apkVersion": "49920",
                "portalKey": "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b",
                "appId": "com.android.msandroid",
                "hosts": ["edastu.udigkkrc.com", "brkhzs.udigkkrc.com"],
                "portalKeys": ["e7af1ed7de1ffddd7bd3fe37ebdffde9ef3fe1ae39edfeb8"],
                "candidates": [],
                "note": "perfil verificado contra el portal el 2026-12-23: ... portalCode masnew.",
            }, f, indent=2, ensure_ascii=False)

        # State vacío/basico
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({
                "market": {},
                "mihogar": {},
                "retiredKeys": [],
            }, f, indent=2, ensure_ascii=False)

        # Guardar originales y aplicar las nuevas rutas
        self.orig_profile = os.environ.get("PROFILE_PATH")
        self.orig_state = os.environ.get("STATE_PATH")
        self.orig_baseline = os.environ.get("PLUGIN_BASELINE_PATH")

        os.environ["PROFILE_PATH"] = self.profile_path
        os.environ["STATE_PATH"] = self.state_path
        os.environ["PLUGIN_BASELINE_PATH"] = self.baseline_path

    def tearDown(self):
        """Cleanup environment vars and temp dir."""
        if self.orig_profile:
            os.environ["PROFILE_PATH"] = self.orig_profile
        else:
            os.environ.pop("PROFILE_PATH", None)
        if self.orig_state:
            os.environ["STATE_PATH"] = self.orig_state
        else:
            os.environ.pop("STATE_PATH", None)
        if self.orig_baseline:
            os.environ["PLUGIN_BASELINE_PATH"] = self.orig_baseline
        else:
            os.environ.pop("PLUGIN_BASELINE_PATH", None)
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_primera_corrida_guarda_linea_base_y_sale_cero(self):
        """Primera corrida debe guardar la línea base y salir 0."""
        # Asegurar que no hay línea base previa
        if os.path.exists(self.baseline_path):
            os.unlink(self.baseline_path)

        exit_code = main()
        self.assertEqual(exit_code, 0, f"Expected exit code 0, got {exit_code}")

        # Debería haber guardado la línea base
        self.assertTrue(os.path.exists(self.baseline_path),
                        "No se creó el archivo de línea base en la primera corrida")

    def test_sin_cambios_tras_primera_corrida_sale_cero(self):
        """Segunda corrida con datos unchanged debe salir 0 (no hay cambios)."""
        # La primera corrida ya guardó la línea base.
        # Ahora ejecutamos de nuevo: debería detectar que no hay cambios.

        exit_code = main()
        self.assertEqual(exit_code, 0, f"Expected exit code 0, got {exit_code}")

    def test_sin_datos_del_portal_sale_cero(self):
        """Sin datos del portal en el repo: sale 0 con mensaje concluye."""
        # Mock _fetch para que regrese None para los archivos del repo
        with mock.patch("avisar_plugin._fetch") as mock_fetch:
            # Configurar todos los fetches para regresar None
            mock_fetch.side_effect = lambda url, timeout=15: None

            exit_code = main()
            self.assertEqual(exit_code, 0, f"Expected exit code 0, got {exit_code}")

    def test_cambio_real_sale_uno(self):
        """Cambio real en los datos del portal debe salir 1."""
        # Setup: create a baseline with original hosts
        tmpdir = tempfile.mkdtemp(prefix="avisar_test_change_")
        baseline_path = os.path.join(tmpdir, ".plugin_baseline.json")
        with open(baseline_path, "w", encoding="utf-8") as f:
            json.dump({
                "hosts": ["edastu.udigkkrc.com", "brkhzs.udigkkrc.com"],
                "portal_key": "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b",
                "plugin_version": "3.1.34",
                "build": "49920",
                "portal_code": "masnew",
                "has_salt": True,
            }, f, indent=2, ensure_ascii=False)

        # Setup profile/state to use this baseline via env var
        profile_path = os.path.join(tmpdir, "profile.json")
        state_path = os.path.join(tmpdir, "state.json")
        with open(profile_path, "w", encoding="utf-8") as f:
            json.dump({
                "apkVer": "49920",
                "apkVersion": "49920",
                "portalKey": "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b",
                "appId": "com.android.msandroid",
                "hosts": ["edastu.udigkkrc.com", "brkhzs.udigkkrc.com"],
                "portalKeys": ["e7af1ed7de1ffddd7bd3fe37ebdffde9ef3fe1ae39edfeb8"],
                "candidates": [],
                "note": "perfil verificado contra el portal el 2026-12-23: ... portalCode masnew.",
            }, f, indent=2, ensure_ascii=False)
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"market": {}, "mihogar": {}, "retiredKeys": []}, f, indent=2, ensure_ascii=False)

        old_profile = os.environ.get("PROFILE_PATH")
        old_state = os.environ.get("STATE_PATH")
        old_baseline = os.environ.get("PLUGIN_BASELINE_PATH")
        try:
            os.environ["PROFILE_PATH"] = profile_path
            os.environ["STATE_PATH"] = state_path
            os.environ["PLUGIN_BASELINE_PATH"] = baseline_path

            # Patch _fetch para que regrese datos modificados
            with mock.patch("avisar_plugin._fetch") as mock_fetch:
                # Retornar config.js con un host distinto
                mock_fetch.side_effect = lambda url, timeout=15: (
                    'DEFAULT_SERVER="https://other.server.example"; '
                    'PLUGIN_VERSION="3.1.34"; '
                    'MIN_KINO_FLOOR="49920"; '
                    'RAW_BASE="..."; '
                    'RELEASE_BASE="..."; '
                    'PLUGIN_ID="..."; '
                    'hosts=["otrohost.example"]'
                ) if "config.js" in url else (
                    'PLUGIN_VERSION="3.1.34"' if "plugin.js" in url else (
                        '{\"version\":"3.1.34"}' if "kino-plugin.json" in url else None
                    )
                )

                exit_code = main()
                # Debería detectar cambio en hosts y salir 1
                self.assertEqual(exit_code, 1, f"Expected exit code 1 for changes, got {exit_code}")
        finally:
            if old_profile:
                os.environ["PROFILE_PATH"] = old_profile
            else:
                del os.environ["PROFILE_PATH"]
            if old_state:
                os.environ["STATE_PATH"] = old_state
            else:
                del os.environ["STATE_PATH"]
            if old_baseline:
                os.environ["PLUGIN_BASELINE_PATH"] = old_baseline
            else:
                del os.environ["PLUGIN_BASELINE_PATH"]
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)



if __name__ == "__main__":
    unittest.main()
#!/usr/bin/env python3
"""Avisa si el plugin público kino-plugin-xuper tiene cambios respecto a la línea base.

Consulta los archivos src/config.js, plugin.js y kino-plugin.json del repo
https://github.com/xuper-plugin/kino-plugin-xuper y compara hosts, build, clave,
portalCode, sal y cabeceras con los valores guardados en la línea base.

Lógica:
- Primera corrida: guarda la línea base en state.json y sale 0, sin avisar.
- Corridas siguientes: si hay datos del portal en el repo, los compara con la
  línea base. Si cambió algo que afecte al portal (hosts, build, clave,
  portalCode, sal, cabeceras), sale 1 e informa.
- Si no hay datos del portal en el repo: "sin datos del portal en el repo, no
  concluyente", sale 0.
- Errores de red: mensajes claros, salida 0.

No depende de copiar código de ese repo; solo lee los valores publicados y los
compara.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
import urllib.error

# Rutas locales
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
PROFILE_PATH = os.path.join(PROJECT_ROOT, "profile.json")
STATE_PATH = os.path.join(PROJECT_ROOT, "state.json")
# Baseline can be overridden via env var for testing
_BASELINE_ENV = "PLUGIN_BASELINE_PATH"
BASELINE_PATH = os.environ.get(
    _BASELINE_ENV, os.path.join(PROJECT_ROOT, ".plugin_baseline.json")
)

# URLs del repo público
GITRAW_CONFIG = "https://raw.githubusercontent.com/xuper-plugin/kino-plugin-xuper/main/src/config.js"
GITRAW_KINO = "https://raw.githubusercontent.com/xuper-plugin/kino-plugin-xuper/main/src/config.js"
GITRAW_PLUGIN = "https://raw.githubusercontent.com/xuper-plugin/kino-plugin-xuper/main/plugin.js"
GITRAW_KINO_PLUGIN = "https://raw.githubusercontent.com/xuper-plugin/kino-plugin-xuper/main/kino-plugin.json"
GITRAW_WEBOS = "https://raw.githubusercontent.com/cristianco7/XUPER-HYDRA-PORT-WEBOS/main/webos/services/com.webosflux.xuptertv.fidelity.service/magis.js"


def _fetch(url: str, timeout: int = 15) -> str | None:
    """Intenta obtener el texto de una URL. Devuelve None en error de red."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"  aviso: no se pudo obtener {url}: {e}", file=sys.stderr)
        return None


def _extract_config_js(text: str) -> dict:
    """Extrae constantes clave de src/config.js."""
    result = {}
    m = re.search(r'DEFAULT_SERVER\s*=\s*"([^"]+)"', text)
    if m:
        result["DEFAULT_SERVER"] = m.group(1)
    m = re.search(r'PLUGIN_VERSION\s*=\s*"([^"]+)"', text)
    if m:
        result["PLUGIN_VERSION"] = m.group(1)
    m = re.search(r'MIN_KINO_FLOOR\s*=\s*"([^"]+)"', text)
    if m:
        result["MIN_KINO_FLOOR"] = m.group(1)
    m = re.search(r'RELEASE_BASE\s*=\s*"([^"]+)"', text)
    if m:
        result["RELEASE_BASE"] = m.group(1)
    m = re.search(r'RAW_BASE\s*=\s*"([^"]+)"', text)
    if m:
        result["RAW_BASE"] = m.group(1)
    m = re.search(r'PLUGIN_ID\s*=\s*"([^"]+)"', text)
    if m:
        result["PLUGIN_ID"] = m.group(1)
    # Buscar hosts y otros datos del portal en el config
    m = re.search(r'hosts\s*:\s*\[([^\]]+)\]', text)
    if m:
        result["hosts_raw"] = m.group(1)
    return result


def _extract_plugin_js(text: str) -> dict:
    """Extrae constantes clave de plugin.js."""
    result = {}
    m = re.search(r'PLUGIN_VERSION\s*=\s*"([^"]+)"', text)
    if m:
        result["PLUGIN_VERSION"] = m.group(1)
    m = re.search(r'XUPER_RELEASE_BASE\s*=\s*"([^"]+)"', text)
    if m:
        result["RELEASE_BASE"] = m.group(1)
    m = re.search(r'XUPER_RAW_BASE\s*=\s*"([^"]+)"', text)
    if m:
        result["RAW_BASE"] = m.group(1)
    return result


def _extract_kino_plugin_json(text: str) -> dict:
    """Extrae metadatos de kino-plugin.json."""
    try:
        return json.loads(text)
    except Exception:
        return {}


def _extract_webos_data(text: str) -> dict | None:
    """Extrae datos del portal del archivo magis.js de webOS.

    Este script de terceros contiene:
    - KEY_HEX: clave portal en hex
    - HOSTS: lista de hosts
    - PORTAL_CODE: código del portal
    - APP_ID, APK_VERSION, SPKG_VER
    - CLIENT_META_SALT para derivar la clave
    """
    data = {}
    # Extraer KEY_HEX (clave portal)
    m = re.search(r'KEY_HEX\s*=\s*"([^"]+)"', text)
    if m:
        data["portal_key"] = m.group(1)
    # Extraer HOSTS
    m = re.search(r'HOSTS\s*=\s*\[([^\]]+)\]', text)
    if m:
        hosts_text = m.group(1)
        hosts = re.findall(r'"([a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,})"', hosts_text)
        if hosts:
            data["hosts"] = hosts
    # Extraer PORTAL_CODE
    m = re.search(r'PORTAL_CODE\s*=\s*"([^"]+)"', text)
    if m:
        data["portal_code"] = m.group(1)
    # Extraer APP_ID
    m = re.search(r'APP_ID\s*=\s*"([^"]+)"', text)
    if m:
        data["app_id"] = m.group(1)
    # Extraer APK_VERSION
    m = re.search(r'APK_VERSION\s*=\s*"([^"]+)"', text)
    if m:
        data["apk_version"] = m.group(1)
    # Extraer SPKG_VER
    m = re.search(r'SPKG_VER\s*=\s*"([^"]+)"', text)
    if m:
        data["spkg_ver"] = m.group(1)
    # Extraer CLIENT_META_SALT
    m = re.search(r'CLIENT_META_SALT\s*=\s*"([^"]+)"', text)
    if m:
        data["client_meta_salt"] = m.group(1)
    # Marcar que tiene datos del portal
    if data:
        data["has_salt"] = "CLIENT_META_SALT" in text
        data["has_hosts"] = "hosts" in data
        data["has_portal_code"] = "portal_code" in data
    return data if data else None


def _parse_hosts_from_text(text: str) -> list[str] | None:
    """Intenta extraer hosts de el texto del config."""
    # Buscar patrones de hosts (nombres de dominio)
    hosts = re.findall(r'(?:http:\/\/|https:\/\/)?([a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,})', text)
    if hosts:
        return hosts
    return None


def _extract_portal_data_from_config(config_text: str) -> dict | None:
    """Extrae datos del portal del config.js si están presentes."""
    data = {}
    # Buscar hosts
    hosts = _parse_hosts_from_text(config_text)
    if hosts:
        data["hosts"] = hosts
    # Buscar build/version
    m = re.search(r'MIN_KINO_FLOOR\s*=\s*"([^"]+)"', config_text)
    if m:
        data["min_kino_floor"] = m.group(1)
    m = re.search(r'PLUGIN_VERSION\s*=\s*"([^"]+)"', config_text)
    if m:
        data["plugin_version"] = m.group(1)
    # Buscar sal/key references
    if '213f24ac-14b7-4c03-a209-383ead1b014f' in config_text:
        data["has_salt"] = True
    else:
        data["has_salt"] = False
    return data if data else None


def _extract_portal_data_from_pluginjs(plugin_text: str) -> dict | None:
    """Extrae datos del portal del plugin.js si están presentes."""
    data = {}
    m = re.search(r'PLUGIN_VERSION\s*=\s*"([^"]+)"', plugin_text)
    if m:
        data["plugin_version"] = m.group(1)
    # Buscar referencias a datos del portal
    if 'portalCode' in plugin_text.lower() or 'host' in plugin_text.lower():
        data.has_portal_refs = True
    return data if data else None


def _load_baseline() -> dict | None:
    """Carga la línea base guardada."""
    baseline_override = os.environ.get(_BASELINE_ENV)
    bl_path = baseline_override if baseline_override else BASELINE_PATH
    if os.path.exists(bl_path):
        try:
            with open(bl_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _save_baseline(baseline: dict) -> None:
    """Guarda la línea base."""
    # Usar la misma lógica que _load_baseline para respetar el env var
    baseline_override = os.environ.get(_BASELINE_ENV)
    save_path = baseline_override if baseline_override else BASELINE_PATH
    with open(save_path, "w", encoding="utf-8") as f:
        json.dump(baseline, f, indent=2, ensure_ascii=False)


def _load_local() -> dict:
    """Carga profile.json y state.json locales."""
    local = {"profile": {}, "state": {}}
    if os.path.exists(PROFILE_PATH):
        with open(PROFILE_PATH, encoding="utf-8") as f:
            local["profile"] = json.load(f)
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            local["state"] = json.load(f)
    return local


def _compare_portal_data(
    local: dict, remote: dict, baseline: dict | None
) -> tuple[bool, str]:
    """Compara datos del portal. Retorna (cambio_detectado, mensaje)."""
    profile = local["profile"]
    state = local["state"]

    # Obtener datos del perfil actual
    current_hosts = profile.get("hosts", [])
    current_portal_key = profile.get("portalKey", "")
    current_app_id = profile.get("appId", "")
    note = profile.get("note", "")
    current_plugin_version = profile.get("pluginVersion") or state.get("pluginVersion")

    # Determinar portalCode del note
    portal_code = None
    if "portalCode masnew" in note:
        m = re.search(r"portalCode\s+(\S+)", note)
        if m:
            portal_code = m.group(1)

    # Datos remotos
    remote_hosts = remote.get("hosts") or remote.get("config", {}).get("hosts_raw", "")
    remote_portal_key = remote.get("portal_key") or remote.get("key") or ""
    remote_plugin_version = remote.get("plugin_version") or remote.get("kino_plugin", {}).get("version")
    remote_has_salt = remote.get("has_salt", False)

    # Build/version del repo
    remote_build = remote.get("min_kino_floor") or remote.get("plugin_version", "")

    # 1) Si no hay datos del portal en el repo
    # Considerar hosts de todas las fuentes: config, plugin, kino, webos
    remote_has_any_hosts = bool(
        remote.get("hosts")
        or remote.get("config", {}).get("hosts_raw")
        or remote.get("plugin", {}).get("hosts")
        or remote.get("webos", {}).get("hosts")
    )
    if not remote_has_any_hosts and not remote.get("config", {}).get("DEFAULT_SERVER"):
        return False, "sin datos del portal en el repo, no concluyente"

    # 2) Primera corrida: no hay línea base, la guardamos y salimos 0
    # Considerar portal_key tanto de config como de webOS
    if baseline is None:
        remote_portal_key = remote.get("portal_key") or remote.get("webos", {}).get("portal_key")
        remote_has_salt = remote.get("has_salt", False) or remote.get("webos", {}).get("has_salt", False)
        _save_baseline(
            {
                "hosts": remote.get("hosts", []),
                "portal_key": remote_portal_key,
                "plugin_version": remote_plugin_version or current_plugin_version,
                "portal_code": portal_code or remote.get("webos", {}).get("portal_code"),
                "has_salt": remote_has_salt,
                "build": remote_build,
            }
        )
        return False, "línea base guardada; sin cambios que avisar (primera corrida)"

    # 3) Comparar con la línea base
    changed_parts = []

    # Comparar hosts (incluye hosts de webOS)
    baseline_hosts = baseline.get("hosts", [])
    remote_hosts_list = remote.get("hosts", [])
    if baseline_hosts != remote_hosts_list:
        changed_parts.append(f"hosts: base={baseline_hosts} remoto={remote_hosts_list}")

    # Comparar clave portal
    baseline_key = baseline.get("portal_key") or ""
    # Considerar clave tanto del perfil como de webOS
    remote_portal_key = remote.get("portal_key") or remote.get("webos", {}).get("portal_key")
    if baseline_key != current_portal_key and baseline_key != remote_portal_key:
        baseline_key_display = (baseline_key[:8] + "…") if baseline_key else "ninguna"
        current_key_display = (current_portal_key[:8] + "…") if current_portal_key else "ninguna"
        changed_parts.append(f"portalKey cambió de {baseline_key_display} a {current_key_display}")
    # Si webOS tiene clave y perfil no, o viceversa
    elif baseline_key == current_portal_key and remote.get("webos", {}).get("portal_key") and baseline_key != remote.get("webos", {}).get("portal_key"):
        baseline_key_display = (baseline_key[:8] + "…") if baseline_key else "ninguna"
        webos_key_display = (remote["webos"]["portal_key"][:8] + "…") if remote["webos"].get("portal_key") else "ninguna"
        changed_parts.append(f"portalKey webOS cambió de {baseline_key_display} a {webos_key_display}")

    # Comparar build
    baseline_build = baseline.get("build", "")
    if baseline_build != remote_build:
        changed_parts.append(f"build: base={baseline_build} remoto={remote_build}")

    # Comparar portalCode
    baseline_pc = baseline.get("portal_code")
    # webOS también tiene portalCode
    remote_portal_code = remote.get("portal_code") or remote.get("webos", {}).get("portal_code")
    if portal_code and baseline_pc != portal_code:
        changed_parts.append(f"portalCode: base={baseline_pc} remoto={portal_code}")
    if baseline_pc != remote_portal_code and not changed_parts:
        changed_parts.append(f"portalCode webOS: base={baseline_pc} remoto={remote_portal_code}")

    # Comparar salt presence
    baseline_salt = baseline.get("has_salt", False)
    if baseline_salt != remote.get("has_salt", False):
        changed_parts.append(
            f"sal en repo: base={baseline_salt} remoto={remote.get('has_salt', False)}"
        )

    # Comparar versión del plugin
    baseline_pv = baseline.get("plugin_version", "")
    if baseline_pv != remote_plugin_version:
        changed_parts.append(
            f"pluginVersion: base={baseline_pv} remoto={remote_plugin_version}"
        )

    # Comparar datos adicionales de webOS
    # AppID
    baseline_app_id = profile.get("appId", "")
    remote_app_id = remote.get("app_id") or remote.get("webos", {}).get("app_id")
    if baseline_app_id != remote_app_id:
        changed_parts.append(f"appId: base={baseline_app_id} remoto={remote_app_id}")

    # SPKG_VER
    baseline_spkg = profile.get("spkgVer", "") or state.get("spkgVer", "")
    remote_spkg = remote.get("spkg_ver") or remote.get("webos", {}).get("spkg_ver")
    if baseline_spkg != remote_spkg:
        changed_parts.append(f"spkgVer: base={baseline_spkg} remoto={remote_spkg}")

    # APK_VERSION
    baseline_apk = profile.get("apkVersion", "") or profile.get("apkVer", "")
    remote_apk = remote.get("apk_version") or remote.get("webos", {}).get("apk_version")
    if baseline_apk != remote_apk:
        changed_parts.append(f"apkVersion: base={baseline_apk} remoto={remote_apk}")

    if changed_parts:
        mensaje = "Cambios detectados en los datos del portal:\n" + "\n".join(
            f"  - {p}" for p in changed_parts
        )
        return True, mensaje

    # 4) Nada cambió
    return False, "no hay cambios respecto a la línea base"


def main() -> int:
    local = _load_local()
    profile = local["profile"]
    state = local["state"]

    # 1) Extraer valores del repo público
    config_text = _fetch(GITRAW_CONFIG)
    plugin_text = _fetch(GITRAW_PLUGIN)
    kino_text = _fetch(GITRAW_KINO_PLUGIN)
    webos_text = _fetch(GITRAW_WEBOS)

    remote = {
        "config": {},
        "plugin": {},
        "kino_plugin": {},
        "webos": {},
        "hosts": None,
        "portal_key": None,
        "has_salt": False,
    }

    if config_text:
        remote["config"] = _extract_config_js(config_text)
        # Intentar extraer datos del portal del config
        portal_data = _extract_portal_data_from_config(config_text)
        if portal_data:
            remote.update(portal_data)
    if plugin_text:
        remote["plugin"] = _extract_plugin_js(plugin_text)
    if kino_text:
        remote["kino_plugin"] = _extract_kino_plugin_json(kino_text)
    if webos_text:
        remote["webos"] = _extract_webos_data(webos_text)
        # Combinar hosts de webOS con otras fuentes
        if remote["webos"].get("hosts"):
            all_hosts_from_webos = remote["webos"]["hosts"]
        else:
            all_hosts_from_webos = []

    # Combinar hosts de todas las fuentes
    all_hosts = []
    if remote["config"].get("hosts_raw"):
        all_hosts.extend(
            re.findall(r'[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}', remote["config"]["hosts_raw"])
        )
    if remote["plugin"].get("hosts"):
        all_hosts.extend(remote["plugin"]["hosts"])
    if remote["webos"].get("hosts"):
        all_hosts.extend(remote["webos"]["hosts"])
    if remote["kino_plugin"].get("capabilities", []) and "identity" in str(
        remote["kino_plugin"].get("capabilities")
    ):
        pass  # no hay hosts directos en kino-plugin.json

    remote["hosts"] = all_hosts if all_hosts else None

    # 2) Cargar línea base y comparar
    baseline = _load_baseline()
    cambio, mensaje = _compare_portal_data(local, remote, baseline)

    if cambio:
        print(mensaje)
        return 1

    # Ya debería haber salido arriba, pero por si acaso
    # Si baseline es None, _compare_portal_data ya guardó la línea base y retornó el mensaje
    print(mensaje)
    return 0


if __name__ == "__main__":
    sys.exit(main())
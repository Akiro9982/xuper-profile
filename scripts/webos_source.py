"""Fuente pública webOS (magis.js): extracción y validación compartida.

La usan tanto scripts/avisar_plugin.py como scripts/actualizar_perfil.py.
El archivo magis.js publica el bloque `HOSTS = [ ... ]` (10 hosts en líneas
siguientes) y las constantes `PORTAL_CODE`, `APP_ID`, `APK_VERSION`, `SPKG_VER`,
`CLIENT_META_SALT` y `KEY_HEX`. Si falta cualquiera de esos datos, o no son los
esperados, se lanza WebosSourceError con un mensaje claro y quien llama debe
abortar sin publicar nada.
"""
from __future__ import annotations

import re
import urllib.request

WEBOS_RAW_URL = (
    "https://raw.githubusercontent.com/cristianco7/XUPER-HYDRA-PORT-WEBOS/main/"
    "webos/services/com.webosflux.xuptertv.fidelity.service/magis.js"
)
UA = "okhttp/4.9.3"

EXPECTED_HOSTS = 10
EXPECTED_PORTAL_CODE = "masnew"
EXPECTED_APP_ID = "com.android.msandroid"
EXPECTED_APK_VER = "49920"
EXPECTED_SALT = "213f24ac-14b7-4c03-a209-383ead1b014f"


class WebosSourceError(ValueError):
    """La fuente webOS no se pudo obtener o no trae los datos esperados."""


def extract_webos_data(js: str) -> dict:
    """Extrae y valida los datos del portal desde el texto de magis.js."""
    fields = {
        "KEY_HEX": r'KEY_HEX\s*=\s*"([^"]+)"',
        "PORTAL_CODE": r'PORTAL_CODE\s*=\s*"([^"]+)"',
        "APP_ID": r'APP_ID\s*=\s*"([^"]+)"',
        "APK_VERSION": r'APK_VERSION\s*=\s*"([^"]+)"',
        "SPKG_VER": r'SPKG_VER\s*=\s*"([^"]+)"',
        "CLIENT_META_SALT": r'CLIENT_META_SALT\s*=\s*"([^"]+)"',
    }
    found = {}
    missing = []
    for name, pattern in fields.items():
        m = re.search(pattern, js)
        if m:
            found[name] = m.group(1)
        else:
            missing.append(name)
    m = re.search(r"HOSTS\s*=\s*\[(.*?)\]", js, re.S)
    hosts = re.findall(r'"([^"\s]+)"', m.group(1)) if m else []
    if not hosts:
        missing.append("HOSTS")
    if missing:
        raise WebosSourceError("magis.js incompleto: falta " + ", ".join(missing))

    problems = []
    if len(hosts) != EXPECTED_HOSTS:
        problems.append(f"se esperaban {EXPECTED_HOSTS} hosts en HOSTS y hay {len(hosts)}")
    if found["PORTAL_CODE"] != EXPECTED_PORTAL_CODE:
        problems.append(f"PORTAL_CODE={found['PORTAL_CODE']!r} (se espera {EXPECTED_PORTAL_CODE!r})")
    if found["APP_ID"] != EXPECTED_APP_ID:
        problems.append(f"APP_ID={found['APP_ID']!r} (se espera {EXPECTED_APP_ID!r})")
    if found["APK_VERSION"] != EXPECTED_APK_VER:
        problems.append(f"APK_VERSION={found['APK_VERSION']!r} (se espera {EXPECTED_APK_VER!r})")
    if found["CLIENT_META_SALT"] != EXPECTED_SALT:
        problems.append(f"CLIENT_META_SALT={found['CLIENT_META_SALT']!r} (se espera {EXPECTED_SALT!r})")
    if problems:
        raise WebosSourceError("magis.js no coincide con lo esperado: " + "; ".join(problems))

    m = re.search(r'FIXED_RESERVE1\s*=\s*"([^"]+)"', js)
    data = {
        "portal_key": found["KEY_HEX"],
        "hosts": hosts,
        "portal_code": found["PORTAL_CODE"],
        "app_id": found["APP_ID"],
        "apk_version": found["APK_VERSION"],
        "spkg_ver": found["SPKG_VER"],
        "client_meta_salt": found["CLIENT_META_SALT"],
        "reserve1": m.group(1) if m else "",
        "has_salt": True,
        "has_hosts": True,
        "has_portal_code": True,
    }
    return data


def fetch_webos_data(url: str = WEBOS_RAW_URL, timeout: int = 30) -> dict:
    """Descarga magis.js y devuelve los datos validados; lanza WebosSourceError."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            js = r.read().decode("utf-8", "replace")
    except Exception as e:
        raise WebosSourceError(f"no se pudo obtener magis.js ({e})") from e
    return extract_webos_data(js)

#!/usr/bin/env python3
"""Actualización automática del perfil del portal (detecta → extrae → verifica → publica).

Flujo:
 1. Fuente (por defecto Mi Hogar: HEAD a ultima.apk comparando ETag/
    Last-Modified/longitud con state.json; o --market con MarketServer).
    Primera vez = línea base (no descarga nada). Si la huella quedó pendiente
    de un fallo pasajero, se reintenta aunque no cambie.
 2. Al detectar un md5 nuevo, descarga el APK al temporal (nunca al repo).
 3. Extrae candidatos de clave/build del APK (extraer_candidatos.py). Si todas
    las claves extraídas ya son conocidas o están retiradas, informa «APK sin
    material nuevo» (caso B) sin sondear el portal; con --fallback-market prueba
    entonces el market.
 4. Verifica cada candidato contra el portal real en serie: primero
    `config/get` (barato, no crea cuenta) y, en cuanto uno pasa, la cadena
    completa de inmediato; si funciona se detiene sin probar más candidatos.
    Si la cadena falla, sigue con el siguiente candidato que pase config/get.
    Si ninguno pasa config/get, prueba la cadena en los 3 primeros (el perfil
    vigente va primero). Reintenta ante errores pasajeros (portal100024, red,
    HTTP 5xx/429 con Retry-After) y cambia de host. Las claves retiradas
    (portal200001) se descartan y se guardan en la lista negra `retiredKeys`
    de state.json.
 5. Si ningún candidato pasa, reverifica el perfil vigente: si sigue vivo, no
    es un fallo (sin cambios). Si falla de forma pasajera, deja la huella
    pendiente para el próximo run; si es determinista, abre Issue (código 1)
    y avanza la línea base.
 6. Solo si la cadena completa pasa, escribe el nuevo profile.json (salvo
    --dry-run) fusionando con el anterior y dejando las claves viejas como
    candidatas. Si nada pasa: no toca profile.json. Códigos de salida:
    0 = verificado/sin cambios, 2 = APK sin material nuevo, 1 = fallo
    determinista (el workflow abre una Issue), 3 = fallo pasajero pendiente
    de reintento (el workflow no lo marca como error).

Uso local:
  python scripts/actualizar_perfil.py --apk C:\\ruta\\nueva.apk --dry-run
  python scripts/actualizar_perfil.py --market
  python scripts/actualizar_perfil.py --source mihogar --fallback-market
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from extraer_candidatos import extract_from_apk          # noqa: E402
from portal_client import Candidate, PortalClient, PortalError, RETIRED  # noqa: E402
from webos_source import (  # noqa: E402
    WEBOS_RAW_URL, WebosSourceError, extract_webos_data, fetch_webos_data,
)

UA = "okhttp/4.9.3"
MARKET = "http://jetsb.hgwtqrpmo.com/MarketServer/update"
MIHOGAR_DEFAULT_URL = "https://mitvhogar.com/tvp/ultima.apk"


def _fetch_webos_data() -> dict:
    """Descarga y valida magis.js con el helper compartido (webos_source).

    Lanza WebosSourceError si falla la red o faltan datos esperados.
    """
    return fetch_webos_data(WEBOS_RAW_URL)

# Builds que la familia Mi Hogar/framework usa en cabecera/cuerpo aunque el
# literal no aparezca en el dex (la cabecera la pone el interceptor).
MIHOGAR_BUILDS = ["49920", "49902", "43404"]
# Paquetes conocidos del market (skill §13) + el del cliente móvil 5.x.
DEFAULT_PACKAGES = ["com.android.mgstv", "com.android.msandroid", "com.msandroid.mobile",
                    "com.interactive.brasiliptv", "com.google.android.youtube.tvpremium12",
                    "com.fczx.xuper"]
MAX_PROBES = 80          # topes de sondeo config/get por ejecución
FULL_TRIES = 3           # verificaciones completas si config/get no decide

# Formas de cliente conocidas (appId + spkgVer/sysVersion). La forma móvil es
# el "9" corto de 5.x; la clásica lleva la cadena larga de release.
SHAPES = [
    {"appId": "com.android.msandroid",
     "spkgVer": "2026-11-18 18:04:33_35_15_6.1.90-perf+",
     "sysVersion": "2026-11-18 18:04:33_35_15_6.1.90-perf+",
     "hosts": ["brkhzs.udigkkrc.com", "fuxok.nguvmqhpk.com"]},
    {"appId": "com.msandroid.mobile", "spkgVer": "9", "sysVersion": "9",
     "hosts": ["eaeylu.bvsvfb8c.com"]},
]


def summary_line(text: str):
    print(text, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")


# --------------------------------------------------------------------- market
def market_check(pkg: str) -> dict | None:
    url = f"{MARKET}?action=checkUpdate&packagenamesAndVersioncodes={pkg},1&language=es&sn="
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read().decode("utf-8", "replace"))
    apps = root.findall(".//App")
    if not apps:
        return None
    def tag(name, el=apps[0]):
        e = el.find(name)
        return (e.text or "").strip() if e is not None and e.text else ""
    return {k: tag(k) for k in ("packageName", "versionName", "versionCode", "url",
                                "spareUrl", "md5Value", "name")}


def mihogar_probe(url: str) -> dict:
    """HEAD a ultima.apk siguiendo redirects: huella para detectar cambios sin descargar."""
    req = urllib.request.Request(url, headers={"User-Agent": UA}, method="HEAD")
    with urllib.request.urlopen(req, timeout=30) as r:
        length = r.headers.get("Content-Length")
        return {
            "etag": (r.headers.get("ETag") or "").strip(),
            "last_modified": (r.headers.get("Last-Modified") or "").strip(),
            "length": int(length) if length and length.isdigit() else 0,
            "final_url": r.geturl(),
        }


def mihogar_changed(seen: dict, now: dict) -> bool:
    """Cambio si difiere algún campo presente en ambas huellas."""
    for k in ("etag", "last_modified", "length", "final_url"):
        a, b = seen.get(k), now.get(k)
        if a and b and a != b:
            return True
    return False


def download(url: str, dest: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    h = hashlib.md5()
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 20):
            h.update(chunk)
            f.write(chunk)
    return h.hexdigest()


def acquire_market(state: dict, args, tmpdir: str):
    """Busca un paquete del market con md5 nuevo y lo descarga.

    Devuelve (apk_path, source_label, market_entry) o None si no hay cambios.
    Las líneas base nuevas se guardan en `state` (el caller decide escribirlo).
    """
    changed_pkg = None
    for pkg in [p.strip() for p in args.packages.split(",") if p.strip()]:
        try:
            info = market_check(pkg)
        except Exception as e:
            print(f"market {pkg}: error de red ({e})")
            continue
        if not info or not info.get("md5Value"):
            print(f"market {pkg}: sin datos (paquete no publicado ahí)")
            continue
        seen = state["market"].get(pkg)
        if not seen:
            state["market"][pkg] = {"md5": info["md5Value"], "versionName": info["versionName"],
                                    "versionCode": info["versionCode"], "status": "baseline"}
            print(f"market {pkg}: línea base v{info['versionName']} ({info['versionCode']}) — no se descarga")
            continue
        if seen.get("md5") == info["md5Value"] and not args.force_download:
            print(f"market {pkg}: sin cambios (v{info['versionName']})")
            continue
        changed_pkg = (pkg, info)
        break
    if not changed_pkg:
        return None
    pkg, info = changed_pkg
    apk_path = os.path.join(tmpdir, "nueva.apk")
    url = info.get("url") or info.get("spareUrl")
    print(f"market {pkg}: NUEVA v{info['versionName']} ({info['versionCode']}) "
          f"md5={info['md5Value']} → descargando")
    md5 = download(url, apk_path)
    if info["md5Value"] and md5.lower() != info["md5Value"].lower():
        print(f"aviso: md5 descargado {md5} != md5 del market {info['md5Value']} "
              "(se sigue, manda la verificación)")
    label = f"market {pkg} v{info['versionName']} ({info['versionCode']}) md5={info['md5Value']}"
    return apk_path, label, info


# ------------------------------------------------------------------ candidatos
def build_candidates(base: dict, keys: list[str], builds: list[str],
                     retired: set[str] | None = None) -> list[Candidate]:
    """Combos (forma × clave × build × hosts) en orden de probabilidad.

    `retired` es la lista negra de claves retiradas (portal200001): se omiten
    para no volver a sondearlas. La clave del perfil vigente siempre se prueba.
    """
    out, seen = [], set()
    retired = {str(k).lower() for k in (retired or set())}

    def add(cand: Candidate):
        sig = (cand.app_id, cand.apk_ver, cand.apk_version, cand.portal_key,
               cand.registration_host, tuple(cand.hosts))
        if sig not in seen and cand.portal_key and cand.apk_ver and cand.hosts:
            seen.add(sig)
            out.append(cand)

    base_cand = Candidate.from_profile(base)
    fresh_keys = [k for k in keys if str(k).lower() not in retired]
    all_keys = list(dict.fromkeys(fresh_keys + ([base_cand.portal_key] if base_cand.portal_key else [])))
    all_builds = list(dict.fromkeys(builds + [base_cand.apk_ver, base_cand.apk_version]))
    # 0) El perfil vigente tal cual, primero: si sigue vivo, reverificarlo no
    #    cuesta nada y garantiza que el incumbente siempre tenga su intento
    #    aunque el APK traiga decenas de claves candidatas ruidosas.
    if base_cand.portal_key:
        add(Candidate(apk_ver=base_cand.apk_ver, apk_version=base_cand.apk_version,
                      portal_key=base_cand.portal_key, reserve1=base_cand.reserve1,
                      app_id=base_cand.app_id, spkg_ver=base_cand.spkg_ver,
                      sys_version=base_cand.sys_version, hosts=list(base_cand.hosts),
                      registration_host=base_cand.registration_host,
                      registration_key=base_cand.registration_key,
                      live_column_id=base_cand.live_column_id))
    # 1) La forma vigente con las claves/builds extraídos: lo más probable.
    for k in all_keys:
        for b in all_builds:
            add(Candidate(apk_ver=b, portal_key=k, reserve1=base_cand.reserve1,
                          app_id=base_cand.app_id, spkg_ver=base_cand.spkg_ver,
                          sys_version=base_cand.sys_version, hosts=list(base_cand.hosts),
                          registration_host=base_cand.registration_host,
                          registration_key=k, live_column_id=base_cand.live_column_id))
    # 2) Las demás formas conocidas (por si la app cambió de familia).
    for shape in SHAPES:
        for k in all_keys:
            for b in all_builds:
                add(Candidate(apk_ver=b, portal_key=k, reserve1=base_cand.reserve1,
                              app_id=shape["appId"], spkg_ver=shape["spkgVer"],
                              sys_version=shape["sysVersion"],
                              hosts=shape["hosts"], registration_key=k,
                              live_column_id=base_cand.live_column_id))
    return out[:MAX_PROBES]


def known_keys_from_profile(base: dict) -> set[str]:
    keys = [base.get("portalKey")] + list(base.get("portalKeys") or [])
    for c in base.get("candidates") or []:
        if isinstance(c, dict):
            keys.append(c.get("portalKey"))
            keys.extend(c.get("portalKeys") or [])
        elif isinstance(c, str):
            keys.append(c)
    return {str(k).lower() for k in keys if k}


def has_new_material(keys: list[str], known_keys: set[str]) -> tuple[bool, list[str]]:
    """True si hay alguna clave extraída que no esté en las conocidas/retiradas."""
    known = {str(k).lower() for k in known_keys}
    new = [k for k in keys if str(k).lower() not in known]
    return bool(new), new


def error_info(cand: Candidate, err: Exception) -> dict:
    if isinstance(err, PortalError):
        code, message, transient, retired = err.code, err.message, err.transient, err.retired
    else:
        code, message = type(err).__name__, str(err)
        transient, retired = False, False
    kind = "retirada" if (retired or code == RETIRED) else ("pasajera" if transient else "determinista")
    return {"apk_ver": cand.apk_ver, "apk_version": cand.apk_version, "app_id": cand.app_id,
            "portal_key": cand.portal_key, "hosts": list(cand.hosts), "code": code,
            "message": message, "kind": kind}


def format_info(info: dict) -> str:
    return (f"apkVer={info['apk_ver']} apkVersion={info['apk_version']} "
            f"app={info['app_id']} clave={info['portal_key'][:8]}… "
            f"host={','.join(info['hosts'])} → {info['code']} {info['message']} "
            f"[{info['kind']}]")


def add_retired_keys(state: dict, infos: list[dict]) -> bool:
    retired = set(state.get("retiredKeys") or [])
    before = len(retired)
    for info in infos:
        if info.get("kind") == "retirada" and info.get("portal_key"):
            retired.add(str(info["portal_key"]).lower())
    if len(retired) != before:
        state["retiredKeys"] = sorted(retired)
        return True
    return False


def cand_sig(cand: Candidate) -> tuple:
    return (cand.app_id, cand.apk_ver, cand.apk_version, cand.portal_key,
            cand.registration_host, cand.registration_key, tuple(cand.hosts))


def _verify_chain(cand: Candidate) -> tuple[bool, dict | PortalError]:
    """Una cadena completa; devuelve (ok, resumen o error), nunca lanza."""
    client = PortalClient(cand, spacing=2.0)
    try:
        return True, client.verify_full()
    except PortalError as e:
        return False, e
    except Exception as e:
        transient = isinstance(e, (TimeoutError, OSError))
        return False, PortalError("red" if transient else type(e).__name__, str(e),
                                  transient=transient)


def verify_candidates(cands: list[Candidate],
                      cache: dict | None = None) -> tuple[Candidate | None, dict, list[str], list[dict]]:
    """Devuelve (ganador, resumen, errores, infos). Nunca lanza por un candidato malo.

    En cuanto un candidato pasa la sonda barata config/get, se verifica la
    cadena completa de inmediato; si funciona, se detiene y no prueba más
    candidatos. Si la cadena falla, sigue con el siguiente candidato que pase
    config/get. Si ninguno pasa config/get, prueba la cadena en los primeros
    FULL_TRIES candidatos (el perfil vigente va primero).

    `cache` guarda el resultado de cada cadena probada (por firma de
    candidato) para no repetirla en la misma ejecución.
    """
    errors: list[str] = []
    infos: list[dict] = []
    cache = cache if cache is not None else {}

    def record_fail(cand: Candidate, err: Exception):
        info = error_info(cand, err)
        errors.append(format_info(info))
        infos.append(info)
        print(f"  cadena FALLA: {format_info(info)}")

    def try_chain(cand: Candidate) -> tuple[bool, dict | PortalError]:
        key = cand_sig(cand)
        if key in cache:
            return cache[key]
        result = _verify_chain(cand)
        cache[key] = result
        return result

    any_config_ok = False
    for i, cand in enumerate(cands):
        print(f"[{i + 1}/{len(cands)}] config/get apkVer={cand.apk_ver} "
              f"apkVersion={cand.apk_version} app={cand.app_id} "
              f"clave={cand.portal_key[:8]}… host={cand.hosts}")
        probe = PortalClient(cand, spacing=1.2, log=lambda *_: None)
        if not probe.config_get_ok():
            continue
        any_config_ok = True
        print("  config/get 200 → verificando cadena completa")
        ok, res = try_chain(cand)
        if ok:
            return cand, res, errors, infos
        record_fail(cand, res)
    if not any_config_ok:
        print("config/get no decidió en ningún candidato; probando cadena en los primeros")
        for cand in cands[:FULL_TRIES]:
            already = cand_sig(cand) in cache
            ok, res = try_chain(cand)
            if ok:
                return cand, res, errors, infos
            if not already:
                record_fail(cand, res)
    return None, {}, errors, infos


def verify_incumbent(base: dict, cache: dict | None = None
                     ) -> tuple[bool, Candidate, dict | PortalError]:
    """Reverifica el perfil vigente tal cual; reutiliza el resultado si ya se probó."""
    cand = Candidate.from_profile(base)
    if not cand.portal_key or not cand.hosts:
        return False, cand, PortalError("protocolo", "perfil vigente sin clave/hosts")
    if cache is not None and cand_sig(cand) in cache:
        ok, res = cache[cand_sig(cand)]
        return ok, cand, res
    ok, res = _verify_chain(cand)
    if cache is not None:
        cache[cand_sig(cand)] = (ok, res)
    return ok, cand, res


def webos_candidate_from_data(base: dict, data: dict) -> Candidate:
    """Construye el Candidate webOS con los datos validados de magis.js."""
    hosts = data["hosts"]
    reg_host = base.get("registrationHost") or ""
    if reg_host not in hosts:
        reg_host = hosts[0]
    return Candidate(
        apk_ver=data["apk_version"],
        apk_version=data["apk_version"],
        portal_key=data["portal_key"],
        reserve1=data.get("reserve1") or Candidate.reserve1,
        app_id=data["app_id"],
        spkg_ver=data["spkg_ver"],
        sys_version=data["spkg_ver"],
        hosts=hosts,
        registration_host=reg_host,
        registration_key=data["portal_key"],
        live_column_id=int(base.get("liveColumnId") or 76182),
    )


def webos_label(data: dict) -> str:
    return (f"webOS pública magis.js (KEY={data['portal_key'][:8]}…, "
            f"hosts={len(data['hosts'])}, portalCode={data['portal_code']})")


def load_webos_backup(base: dict) -> tuple[Candidate, dict, str] | None:
    """Baja y valida magis.js para el respaldo local. Nunca lanza: si falla,
    lo registra en el log y devuelve None para seguir el flujo normal."""
    try:
        data = _fetch_webos_data()
    except WebosSourceError as e:
        print(f"webOS respaldo: no disponible ({e}); se sigue con el flujo normal")
        return None
    return webos_candidate_from_data(base, data), data, webos_label(data)


def try_webos_backup(base: dict, state: dict, args, cache: dict | None = None,
                     market_entry=None, mihogar_entry=None) -> int | None:
    """Respaldo local: cuando Mi Hogar (y market) no aportan material nuevo o
    fallan, prueba el candidato de la fuente webOS contra el portal.

    Solo publica si el portal lo valida y aporta clave, build o hosts nuevos
    respecto al perfil actual. Devuelve 0 si publicó; None si no aplica o falla
    (quien llama sigue con su comportamiento actual)."""
    loaded = load_webos_backup(base)
    if loaded is None:
        return None
    cand, data, label = loaded
    base_cand = Candidate.from_profile(base)
    new_info = (
        cand.portal_key != base_cand.portal_key
        or cand.apk_ver != base_cand.apk_ver
        or cand.apk_version != base_cand.apk_version
        or list(cand.hosts) != list(base_cand.hosts)
    )
    print(f"webOS respaldo: candidato KEY={cand.portal_key[:8]}… build={cand.apk_ver} "
          f"hosts={len(cand.hosts)} portalCode={data['portal_code']}")
    if not new_info:
        print("webOS respaldo: no aporta clave, build ni hosts nuevos respecto al perfil; "
              "no se prueba")
        return None
    winner, res, errors, infos = verify_candidates(
        [cand], cache=cache if cache is not None else {})
    if winner is None:
        print("webOS respaldo: el portal no validó el candidato; se sigue con el flujo normal")
        for e in errors[:3]:
            print(f"  {e}")
        return None
    note = (
        f"perfil verificado contra el portal el {__import__('datetime').date.today().isoformat()}: "
        f"v3/snToken, v8/active, getSlbInfo, getLiveData ({res.get('channels')} canales) y "
        f"stream responden. Fuente: {label} (respaldo local webOS); "
        f"extracción automática (webos_source.py)."
    )
    new_profile = merged_profile(base, winner, note)
    summary_line(f"## ✅ Perfil actualizado desde el respaldo webOS\nFuente: {label}\n"
                 f"- apkVer={winner.apk_ver} appId={winner.app_id} clave={winner.portal_key[:8]}…\n"
                 f"- canales={res.get('channels')} portalCode={res.get('portalCode')}")
    print(f"webOS respaldo: portal validó el candidato ({res.get('channels')} canales)")
    if args.dry_run:
        print("--dry-run: no se escribe profile.json")
        print(json.dumps(new_profile, indent=2, ensure_ascii=False))
    else:
        with open(args.profile, "w", encoding="utf-8") as f:
            json.dump(new_profile, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"escrito {args.profile}")
    add_retired_keys(state, infos)
    record_state(state, args, market_entry, mihogar_entry, "verificado", advance=True)
    return 0


def apply_trusted_webos(base: dict, cand: Candidate, data: dict, source_label: str,
                        args) -> int:
    """Modo confianza (--confiar-fuente): publica los datos de magis.js sin sondear
    el portal. Si el perfil actual ya coincide, no escribe nada."""
    from datetime import date
    base_cand = Candidate.from_profile(base)
    same = (
        cand.apk_ver == base_cand.apk_ver and cand.apk_version == base_cand.apk_version
        and cand.portal_key == base_cand.portal_key and cand.reserve1 == base_cand.reserve1
        and cand.app_id == base_cand.app_id and cand.spkg_ver == base_cand.spkg_ver
        and cand.sys_version == base_cand.sys_version
        and list(cand.hosts) == list(base_cand.hosts)
        and cand.registration_host == base_cand.registration_host
        and cand.registration_key == base_cand.registration_key
    )
    print(f"webOS: modo confianza (--confiar-fuente): no se sondea el portal; origen: {source_label}")
    if same:
        print("webOS: sin cambios respecto a profile.json; no se escribe")
        summary_line(f"## ✅ Sin cambios en la fuente webOS (modo confianza)\n"
                     f"Origen: {source_label}\nEl perfil actual ya coincide; no se toca profile.json.")
        return 0
    note = (
        f"perfil adoptado desde la fuente pública webOS (magis.js) el {date.today().isoformat()} "
        f"en modo confianza (--confiar-fuente, sin verificar contra el portal; la IP de GitHub "
        f"está bloqueada con portal100024). apkVer/apkVersion {cand.apk_ver}, appId {cand.app_id}, "
        f"clave y hosts de la fuente webOS. portalCode {data['portal_code']}."
    )
    new_profile = merged_profile(base, cand, note)
    if "liveColumnId" not in base:
        new_profile.pop("liveColumnId", None)
    print(f"webOS: origen {source_label}; sin sondeo al portal (--confiar-fuente)")
    summary_line(f"## ✅ Perfil actualizado desde la fuente webOS (modo confianza)\n"
                 f"Origen: {source_label}\n- apkVer={cand.apk_ver} appId={cand.app_id} "
                 f"clave={cand.portal_key[:8]}… hosts={len(cand.hosts)}")
    if args.dry_run:
        print("--dry-run: no se escribe profile.json")
        print(json.dumps(new_profile, indent=2, ensure_ascii=False))
    else:
        with open(args.profile, "w", encoding="utf-8") as f:
            json.dump(new_profile, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"escrito {args.profile}")
    return 0


def merged_profile(base: dict, winner: Candidate, note: str) -> dict:
    new = winner.to_profile(note)
    old_keys = [base.get("portalKey")] + list(base.get("portalKeys") or [])
    prev_candidates = [c for c in (base.get("candidates") or []) if isinstance(c, dict)]
    snapshot = {k: base.get(k) for k in
                ("apkVer", "apkVersion", "portalKey", "reserve1", "appId", "spkgVer",
                 "sysVersion", "hosts", "registrationHost", "registrationKey", "note") if base.get(k)}
    new["portalKeys"] = [k for k in dict.fromkeys(old_keys) if k and k != winner.portal_key]
    new["candidates"] = ([snapshot] + prev_candidates)[:3] if snapshot else prev_candidates[:3]
    # Conservar campos extra que el cliente entienda y este script no toque.
    for k in ("liveColumnId", "liveTreeColumnId", "vodRootColumnId", "vodRootColumnIds",
              "homeColumnCode", "columnRootSelector"):
        if base.get(k) is not None and k not in new:
            new[k] = base[k]
    return new


# ------------------------------------------------------------------------ main
def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Actualiza profile.json desde un APK nuevo verificado")
    ap.add_argument("--profile", default="profile.json")
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--apk", help="APK local ya descargado (modo manual/dispatch)")
    ap.add_argument("--apk-url", help="URL directa del APK")
    ap.add_argument("--source", choices=["mihogar", "market", "auto", "webos"], default="mihogar",
                    help="fuente por defecto: mihogar (ultima.apk), market, auto o webos (fuente pública). webos: usa la fuente publica webOS (clave, build, hosts del magis.js).")
    ap.add_argument("--market", action="store_true", help="atajo legacy de --source market")
    ap.add_argument("--fallback-market", action="store_true", help="si Mi Hogar no aporta claves nuevas, probar el market")
    ap.add_argument("--mihogar-url", default=MIHOGAR_DEFAULT_URL,
                    help="URL del updater propio de Mi Hogar")
    ap.add_argument("--packages", default=",".join(DEFAULT_PACKAGES))
    ap.add_argument("--force-download", action="store_true",
                    help="descargar aunque el md5/huella no haya cambiado (reintento manual)")
    ap.add_argument("--dry-run", action="store_true", help="no escribir profile.json ni state.json")
    ap.add_argument("--confiar-fuente", action="store_true",
                    help="solo con --source webos: adoptar los datos de la fuente pública "
                         "sin sondear el portal (modo confianza; el workflow de GitHub lo usa "
                         "porque su IP está bloqueada con portal100024).")
    args = ap.parse_args()

    with open(args.profile, encoding="utf-8") as f:
        base = json.load(f)
    state = {"market": {}}
    if os.path.exists(args.state):
        with open(args.state, encoding="utf-8") as f:
            state = json.load(f)
        state.setdefault("market", {})
    state.setdefault("retiredKeys", [])
    state.setdefault("mihogar", {})

    if args.market:
        args.source = "market"
    if args.confiar_fuente and args.source != "webos":
        print("error: --confiar-fuente solo es válido con --source webos")
        return 2
    apk_path, source_label, market_entry, mihogar_entry = None, "", None, None
    webos_cand = None
    tmpdir = tempfile.mkdtemp(prefix="xuper-apk-")

    if args.apk:
        apk_path, source_label = args.apk, f"apk local {os.path.basename(args.apk)}"
    elif args.apk_url:
        apk_path = os.path.join(tmpdir, "nueva.apk")
        md5 = download(args.apk_url, apk_path)
        source_label = f"apk_url {args.apk_url} (md5 {md5})"
    elif args.source == "mihogar":  # updater propio de Mi Hogar (ultima.apk)
        try:
            now = mihogar_probe(args.mihogar_url)
        except Exception as e:
            print(f"mihogar: HEAD falló ({e})")
            rc = try_webos_backup(base, state, args)
            if rc is not None:
                return rc
            summary_line(f"## ⚠️ Mi Hogar inalcanzable\nHEAD a {args.mihogar_url}: {e}\n\n"
                         "Fallo pasajero de red: se reintentará en el próximo run.")
            return 3
        seen = state.get("mihogar") or {}
        if not seen:
            state["mihogar"] = {**now, "status": "baseline"}
            print(f"mihogar: línea base {now} — no se descarga")
            if not args.dry_run:
                with open(args.state, "w", encoding="utf-8") as f:
                    json.dump(state, f, indent=2, ensure_ascii=False)
            summary_line("## Actualización de perfil\nLínea base de Mi Hogar registrada; nada que hacer.")
            return 0
        retry_pending = seen.get("status") in ("sin_verificar", "pendiente_reintento")
        if not mihogar_changed(seen, now) and not args.force_download and not retry_pending:
            print(f"mihogar: sin cambios (etag={now.get('etag')}, len={now.get('length')})")
            rc = try_webos_backup(base, state, args)
            if rc is not None:
                return rc
            summary_line("## Actualización de perfil\nSin cambios en Mi Hogar (ultima.apk); nada que hacer.")
            return 0
        if retry_pending and not mihogar_changed(seen, now):
            print("mihogar: reintentando la huella pendiente de verificación")
        print(f"mihogar: NUEVA huella {now} → descargando")
        apk_path = os.path.join(tmpdir, "mihogar.apk")
        md5 = download(args.mihogar_url, apk_path)
        mihogar_entry = {**now, "md5": md5}
        source_label = f"mihogar ultima.apk (md5 {md5}, etag {now.get('etag')})"
    elif args.source == "webos":  # fuente pública webOS (magis.js)
        try:
            webos_data = _fetch_webos_data()
        except WebosSourceError as e:
            print(f"webOS: ABORTA: {e}")
            summary_line(f"## ⚠️ Fuente webOS inválida o inalcanzable\n{e}\n\n"
                         "No se publica nada y no se ha tocado profile.json.")
            return 1
        print(f"webOS: fuente {WEBOS_RAW_URL}")
        print(f"webOS: datos extraídos - key={webos_data['portal_key'][:8]}… "
              f"hosts={len(webos_data['hosts'])} apkVer={webos_data['apk_version']} "
              f"appId={webos_data['app_id']} portalCode={webos_data['portal_code']} "
              f"sal={webos_data['client_meta_salt']}")
        webos_cand = webos_candidate_from_data(base, webos_data)
        source_label = webos_label(webos_data)
        print(f"webOS: candidato único creado - clave={webos_data['portal_key'][:8]}… "
              f"build={webos_data['apk_version']} hosts={webos_data['hosts']}")
        if args.confiar_fuente:
            return apply_trusted_webos(base, webos_cand, webos_data, source_label, args)
    else:
        # market o auto: usar misma lógica de adquisición que --fallback-market
        if args.source == "market" or (args.source == "auto" and not args.fallback_market):
            # Fuente directa: market o auto sin forzarlo a Mi Hogar primero
            got = acquire_market(state, args, tmpdir)
            if not got:
                summary_line("## Actualización de perfil\nSin cambios en market; nada que hacer.")
                return 0
            apk_path, source_label, market_entry = got
        else:
            # source == auto con fallback: primero Mi Hogar, si falla o sin material → market
            # Intentar Mi Hogar primero
            try:
                now = mihogar_probe(args.mihogar_url)
            except Exception as e:
                print(f"mihogar: HEAD falló ({e}); probando market")
                now = None
            seen = state.get("mihogar") or {}
            if not seen:
                state["mihogar"] = {**now, "status": "baseline"} if now else {}
                print(f"mihogar: línea base {'registrada' if now else 'falló'} — sin descarga")
            if now:
                if not mihogar_changed(seen, now) and not args.force_download:
                    print(f"mihogar: sin cambios (etag={now.get('etag')}, len={now.get('length')})")
                else:
                    print(f"mihogar: NUEVA huella {now} → descargando")
                    apk_path = os.path.join(tmpdir, "mihogar.apk")
                    md5 = download(args.mihogar_url, apk_path)
                    mihogar_entry = {**now, "md5": md5}
                    source_label = f"mihogar ultima.apk (md5 {md5}, etag {now.get('etag')})"
            # Si Mi Hogar falló o sin material nuevo, probar market
            if not now or args.fallback_market:
                print("Mi Hogar sin material nuevo o falló; probando market...")
                got = acquire_market(state, args, tmpdir)
                if got:
                    apk_path, source_label, market_entry = got
                elif apk_path:
                    print("market: sin cambios; se usa el APK de Mi Hogar")
                else:
                    rc = try_webos_backup(base, state, args)
                    if rc is not None:
                        return rc
                    summary_line("## Actualización de perfil\nSin cambios en Mi Hogar ni en market; nada que hacer.")
                    return 0
            else:
                # Mi Hogar tiene material, usarlo
                source_label = f"mihogar ultima.apk (md5 {mihogar_entry.get('md5')}, etag {mihogar_entry.get('etag')})" if mihogar_entry else "mihogar ultima.apk"
        # Fallback market ya no necesario aquí: la lógica de arriba ya cubre --fallback-market
        # y source == auto usa Mi Hogar → market si es necesario

    fallback_done = False
    is_webos = webos_cand is not None
    cands = [webos_cand] if is_webos else []
    builds = []  # Inicializar builds (necesario para el caso webOS)
    while True:
        if is_webos:
            # Sin --confiar-fuente: el candidato webOS se verifica contra el portal.
            print("webOS: 1 candidato de la fuente pública; se verifica contra el portal")
            break
        print(f"extrayendo candidatos de {source_label}…")
        ex = extract_from_apk(apk_path)
        print(f"package={ex.package} version={ex.version_name} ({ex.version_code}) "
              f"keys={len(ex.keys)} builds={ex.builds}")
        for n in ex.notes:
            print(" -", n)

        known = known_keys_from_profile(base) | set(state.get("retiredKeys") or [])
        new_material, new_keys = has_new_material(ex.keys, known)
        if not new_material:
            if args.fallback_market and not fallback_done and mihogar_entry is not None:
                fallback_done = True
                print("Mi Hogar no aporta claves nuevas; probando fallback al market…")
                got = acquire_market(state, args, tmpdir)
                if got:
                    apk_path, source_label, market_entry = got
                    mihogar_entry = None
                    continue
                print("fallback market: sin cambios o sin paquete md5 nuevo")
            if not ex.keys:
                reason = ("No se extrajo ninguna clave del APK (probablemente empaquetado "
                          "o clave solo en runtime).")
            else:
                reason = ("Las claves extraídas ya son conocidas o están retiradas: "
                          + ", ".join(f"{k[:8]}…" for k in ex.keys))
            print("APK sin material nuevo; probando el respaldo de la fuente webOS…")
            rc = try_webos_backup(base, state, args, market_entry=market_entry,
                                  mihogar_entry=mihogar_entry)
            if rc is not None:
                return rc
            summary_line(f"## ⚠️ APK sin material nuevo\nFuente: {source_label}\n"
                         f"- {reason}\n- builds extraídos: {ex.builds or 'ninguno'}\n\n"
                         "No se ha tocado profile.json. Si el APK está empaquetado, toca el "
                         "caso B (emulador/Frida) y publicar a mano con --apk.")
            record_state(state, args, market_entry, mihogar_entry, "sin_material_nuevo", advance=True)
            return 2
        break

    if is_webos:
        print(f"candidatos: {len(cands)} (webOS, fuente pública)")
    else:
        builds = list(ex.builds)
        if (mihogar_entry is not None or source_label.startswith("mihogar")
                or ex.package == "com.android.mgstxNF"):
            builds = list(dict.fromkeys(MIHOGAR_BUILDS + builds))
        retired = set(state.get("retiredKeys") or [])
        cands = build_candidates(base, ex.keys, builds, retired=retired)
        print(f"candidatos: {len(cands)} (claves nuevas: {len(new_keys)}, retiradas omitidas: {len(retired)})")
    verified_cache: dict = {}
    winner, res, errors, infos = verify_candidates(cands, cache=verified_cache)

    if winner is None:
        # Reverificar siempre el perfil vigente antes de concluir fallo
        # (reutiliza el resultado si ya se probó en esta ejecución).
        ok_base, base_cand, base_res = verify_incumbent(base, cache=verified_cache)
        if ok_base:
            summary_line(f"## ✅ Perfil vigente reverificado\nFuente: {source_label}\n"
                         f"El material extraído no supera al perfil actual "
                         f"(apkVer={base_cand.apk_ver}, clave={base_cand.portal_key[:8]}…); "
                         "no se toca profile.json.")
            record_state(state, args, market_entry, mihogar_entry,
                         "verificado_sin_cambio", advance=True)
            return 0
        base_info = error_info(base_cand, base_res if isinstance(base_res, Exception)
                               else PortalError("inesperado", str(base_res)))
        add_retired_keys(state, infos)
        transient_failure = (base_info["kind"] == "pasajera"
                             or any(i["kind"] == "pasajera" for i in infos))
        lines = "\n".join(f"- {e}" for e in errors[:10])
        if transient_failure:
            tail = ("Fallo pasajero (red/región): se reintentará en el próximo run y la "
                    "línea base no avanza. No se ha tocado profile.json.")
        else:
            tail = ("Fallo determinista (claves retiradas o sin material verificado): la línea "
                    "base avanza para no repetir sondas. No se ha tocado profile.json.")
        summary_line(f"## ⚠️ Ningún candidato verificó\nFuente: {source_label}\n\n{lines}\n"
                     f"- perfil vigente: {format_info(base_info)}\n\n{tail}")
        record_state(state, args, market_entry, mihogar_entry,
                     "pendiente_reintento" if transient_failure else "rechazado",
                     advance=not transient_failure)
        return 3 if transient_failure else 1

    # Si el ganador es el perfil vigente (p. ej. ganó el incumbente tras
    # fallar el material nuevo), no se reescribe nada: sin churn diario.
    base_cand = Candidate.from_profile(base)
    same = (winner.apk_ver == base_cand.apk_ver and winner.apk_version == base_cand.apk_version
            and winner.portal_key == base_cand.portal_key and winner.app_id == base_cand.app_id
            and list(winner.hosts) == list(base_cand.hosts)
            and winner.registration_key == base_cand.registration_key)
    if same:
        summary_line(f"## ✅ Perfil vigente reverificado\nFuente: {source_label}\n"
                     f"El material extraído no supera al perfil actual "
                     f"(apkVer={winner.apk_ver}, clave={winner.portal_key[:8]}…); no se toca profile.json.")
        record_state(state, args, market_entry, mihogar_entry,
                     "verificado_sin_cambio", advance=True)
        return 0

    note = (f"perfil verificado contra el portal el {__import__('datetime').date.today().isoformat()}: "
            f"v3/snToken, v8/active, getSlbInfo, getLiveData ({res.get('channels')} canales) y stream responden. "
            f"Fuente: {source_label}; extracción automática (extraer_candidatos.py).")
    new_profile = merged_profile(base, winner, note)
    summary_line(f"## ✅ Perfil actualizado\nFuente: {source_label}\n"
                 f"- apkVer={winner.apk_ver} appId={winner.app_id} clave={winner.portal_key[:8]}…\n"
                 f"- canales={res.get('channels')} portalCode={res.get('portalCode')}")
    if args.dry_run:
        print("--dry-run: no se escribe profile.json")
        print(json.dumps(new_profile, indent=2, ensure_ascii=False))
    else:
        with open(args.profile, "w", encoding="utf-8") as f:
            json.dump(new_profile, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"escrito {args.profile}")
    add_retired_keys(state, infos)
    record_state(state, args, market_entry, mihogar_entry, "verificado", advance=True)
    return 0


def record_state(state: dict, args, market_entry, mihogar_entry, status: str,
                 advance: bool = True):
    """Actualiza state.json. Si `advance` es False, guarda la huella como pendiente
    y deja la línea base anterior para reintentar en el próximo run."""
    if args.dry_run:
        return
    if market_entry:
        pkg = market_entry["packageName"]
        entry = {"md5": market_entry["md5Value"],
                 "versionName": market_entry["versionName"],
                 "versionCode": market_entry["versionCode"], "status": status}
        if advance:
            state.setdefault("market", {})[pkg] = entry
            state.get("marketPending", {}).pop(pkg, None)
        else:
            state.setdefault("marketPending", {})[pkg] = entry
    if mihogar_entry:
        if advance:
            state["mihogar"] = {**mihogar_entry, "status": status}
            state.pop("mihogarPending", None)
        else:
            state["mihogarPending"] = {**mihogar_entry, "status": status}
    if market_entry or mihogar_entry:
        with open(args.state, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
            f.write("\n")


if __name__ == "__main__":
    sys.exit(main())

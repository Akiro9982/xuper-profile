#!/usr/bin/env python3
"""Actualización automática del perfil del portal (detecta → extrae → verifica → publica).

Flujo:
 1. Fuente (por defecto Mi Hogar: HEAD a ultima.apk comparando ETag/
    Last-Modified/longitud con state.json; o --market con MarketServer).
    Primera vez = línea base (no descarga nada).
 2. Al detectar un md5 nuevo, descarga el APK al temporal (nunca al repo).
 3. Extrae candidatos de clave/build del APK (extraer_candidatos.py).
 4. Verifica cada candidato contra el portal real: primero `config/get`
    (barato, no crea cuenta) y, para el primero que pase (o los 3 primeros si
    config/get no responde en ese grupo), la cadena completa.
 5. Solo si la cadena completa pasa, escribe el nuevo profile.json (salvo
    --dry-run) fusionando con el anterior y dejando las claves viejas como
    candidatas. Si nada pasa: no toca profile.json y sale con código != 0
    para que el workflow abra una Issue.

Uso local:
  python scripts/actualizar_perfil.py --apk C:\\ruta\\nueva.apk --dry-run
  python scripts/actualizar_perfil.py --market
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
from portal_client import Candidate, PortalClient, PortalError  # noqa: E402

UA = "okhttp/4.9.3"
MARKET = "http://jetsb.hgwtqrpmo.com/MarketServer/update"
MIHOGAR_DEFAULT_URL = "https://mitvhogar.com/tvp/ultima.apk"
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


# ------------------------------------------------------------------ candidatos
def build_candidates(base: dict, keys: list[str], builds: list[str]) -> list[Candidate]:
    """Combos (forma × clave × build × hosts) en orden de probabilidad."""
    out, seen = [], set()

    def add(cand: Candidate):
        sig = (cand.app_id, cand.apk_ver, cand.apk_version, cand.portal_key,
               cand.registration_host, tuple(cand.hosts))
        if sig not in seen and cand.portal_key and cand.apk_ver and cand.hosts:
            seen.add(sig)
            out.append(cand)

    base_cand = Candidate.from_profile(base)
    all_keys = list(dict.fromkeys(keys + ([base_cand.portal_key] if base_cand.portal_key else [])))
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


def verify_candidates(cands: list[Candidate]) -> tuple[Candidate | None, dict, list[str]]:
    """Devuelve (ganador, resumen, errores). Nunca lanza por un candidato malo.

    Pasan a la cadena completa hasta FULL_TRIES candidatos que superen
    config/get: una clave puede servir para datos pero estar retirada para
    registro (p. ej. la clave UUID de Mi Hogar), y el siguiente candidato
    (el perfil vigente) debe tener su oportunidad en la misma ejecución.
    """
    errors = []
    shortlist = []
    for i, cand in enumerate(cands):
        if len(shortlist) >= FULL_TRIES:
            break
        print(f"[{i + 1}/{len(cands)}] config/get apkVer={cand.apk_ver} "
              f"app={cand.app_id} clave={cand.portal_key[:8]}… host={cand.hosts}")
        probe = PortalClient(cand, spacing=1.2, log=lambda *_: None)
        if probe.config_get_ok():
            print("  config/get 200 → candidato a cadena completa")
            shortlist.append(cand)
    if not shortlist:
        shortlist = cands[:FULL_TRIES]
        print("config/get no decidió en ningún candidato; probando cadena en los primeros")
    for cand in shortlist:
        client = PortalClient(cand, spacing=2.0)
        try:
            res = client.verify_full()
            return cand, res, errors
        except PortalError as e:
            errors.append(f"apkVer={cand.apk_ver} clave={cand.portal_key[:8]}… → {e.code} {e.message}")
            print(f"  cadena FALLA: {e.code} {e.message}")
        except Exception as e:
            errors.append(f"apkVer={cand.apk_ver} → {type(e).__name__}: {e}")
            print(f"  cadena FALLA: {type(e).__name__}: {e}")
    return None, {}, errors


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
    ap.add_argument("--source", choices=["mihogar", "market"], default="mihogar",
                    help="fuente por defecto: mihogar (ultima.apk) o market")
    ap.add_argument("--market", action="store_true", help="atajo legacy de --source market")
    ap.add_argument("--mihogar-url", default=MIHOGAR_DEFAULT_URL,
                    help="URL del updater propio de Mi Hogar")
    ap.add_argument("--packages", default=",".join(DEFAULT_PACKAGES))
    ap.add_argument("--force-download", action="store_true",
                    help="en modo market, descargar aunque el md5 no haya cambiado")
    ap.add_argument("--dry-run", action="store_true", help="no escribir profile.json ni state.json")
    args = ap.parse_args()

    with open(args.profile, encoding="utf-8") as f:
        base = json.load(f)
    state = {"market": {}}
    if os.path.exists(args.state):
        with open(args.state, encoding="utf-8") as f:
            state = json.load(f)
        state.setdefault("market", {})

    if args.market:
        args.source = "market"
    state.setdefault("mihogar", {})
    apk_path, source_label, market_entry, mihogar_entry = None, "", None, None
    tmpdir = tempfile.mkdtemp(prefix="xuper-apk-")
    changed_pkg = None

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
            summary_line(f"## ⚠️ Mi Hogar inalcanzable\nHEAD a {args.mihogar_url}: {e}")
            return 1
        seen = state.get("mihogar") or {}
        if not seen:
            state["mihogar"] = {**now, "status": "baseline"}
            print(f"mihogar: línea base {now} — no se descarga")
            if not args.dry_run:
                with open(args.state, "w", encoding="utf-8") as f:
                    json.dump(state, f, indent=2, ensure_ascii=False)
            summary_line("## Actualización de perfil\nLínea base de Mi Hogar registrada; nada que hacer.")
            return 0
        if not mihogar_changed(seen, now) and not args.force_download:
            print(f"mihogar: sin cambios (etag={now.get('etag')}, len={now.get('length')})")
            summary_line("## Actualización de perfil\nSin cambios en Mi Hogar (ultima.apk); nada que hacer.")
            return 0
        print(f"mihogar: NUEVA huella {now} → descargando")
        apk_path = os.path.join(tmpdir, "mihogar.apk")
        md5 = download(args.mihogar_url, apk_path)
        mihogar_entry = {**now, "md5": md5}
        source_label = f"mihogar ultima.apk (md5 {md5}, etag {now.get('etag')})"
    else:  # market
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
            if not args.dry_run:
                with open(args.state, "w", encoding="utf-8") as f:
                    json.dump(state, f, indent=2, ensure_ascii=False)
            summary_line("## Actualización de perfil\nSin cambios en el market; nada que hacer.")
            return 0
        pkg, info = changed_pkg
        market_entry = info
        apk_path = os.path.join(tmpdir, "nueva.apk")
        url = info.get("url") or info.get("spareUrl")
        print(f"market {pkg}: NUEVA v{info['versionName']} ({info['versionCode']}) md5={info['md5Value']} → descargando")
        md5 = download(url, apk_path)
        if info["md5Value"] and md5.lower() != info["md5Value"].lower():
            print(f"aviso: md5 descargado {md5} != md5 del market {info['md5Value']} (se sigue, manda la verificación)")
        source_label = f"market {pkg} v{info['versionName']} ({info['versionCode']}) md5={info['md5Value']}"

    print(f"extrayendo candidatos de {source_label}…")
    ex = extract_from_apk(apk_path)
    print(f"package={ex.package} version={ex.version_name} ({ex.version_code}) "
          f"keys={len(ex.keys)} builds={ex.builds}")
    for n in ex.notes:
        print(" -", n)
    if not ex.keys:
        summary_line(f"## ⚠️ Sin material en el APK\nFuente: {source_label}\n"
                     "No se ha tocado profile.json. Hace falta el caso B (emulador/Frida).")
        record_state(state, args, market_entry, mihogar_entry, "sin_candidato")
        return 2

    builds = list(ex.builds)
    if (mihogar_entry is not None or source_label.startswith("mihogar")
            or ex.package == "com.android.mgstxNF"):
        builds = list(dict.fromkeys(MIHOGAR_BUILDS + builds))
    cands = build_candidates(base, ex.keys, builds)
    winner, res, errors = verify_candidates(cands)
    if winner is None:
        summary_line(f"## ⚠️ Ningún candidato verificó\nFuente: {source_label}\n\n" +
                     "\n".join(f"- {e}" for e in errors[:10]) +
                     "\n\nNo se ha tocado profile.json.")
        record_state(state, args, market_entry, mihogar_entry, "sin_verificar")
        return 1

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
        record_state(state, args, market_entry, mihogar_entry, "verificado_sin_cambio")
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
    record_state(state, args, market_entry, mihogar_entry, "verificado")
    return 0


def record_state(state: dict, args, market_entry, mihogar_entry, status: str):
    if args.dry_run:
        return
    if market_entry:
        pkg = market_entry["packageName"]
        state.setdefault("market", {})[pkg] = {"md5": market_entry["md5Value"],
                                "versionName": market_entry["versionName"],
                                "versionCode": market_entry["versionCode"], "status": status}
    if mihogar_entry:
        state["mihogar"] = {**mihogar_entry, "status": status}
    if market_entry or mihogar_entry:
        with open(args.state, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())

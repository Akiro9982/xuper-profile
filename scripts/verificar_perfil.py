#!/usr/bin/env python3
"""Canario: verifica un perfil contra el portal real y contra la app Xuper-KMP.

Uso:
  python scripts/verificar_perfil.py --profile profile.json
  python scripts/verificar_perfil.py --url https://akiro9982.github.io/xuper-profile/profile.json
  python scripts/verificar_perfil.py --profile profile.json --fast   # solo config/get
  python scripts/verificar_perfil.py --profile profile.json --verbose

Cada comprobación imprime OK o FALLO. Nunca imprime OK si algo falla o se omite.

Salida:
  0 = todas las comprobaciones se ejecutaron y pasaron
  1 = alguna comprobación falló
  2 = alguna comprobación se omitió (--fast, --no-stream o no ejecutada)
  3 = fallo pasajero (portal100024, red o HTTP 5xx; reintentar)

Comprobaciones:
  1. Cabeceras obligatorias del portal: X-Request-Trace (UUID v4 nuevo por
     petición) y X-Client-Meta = md5(traceId + sal). Además audita las
     cabeceras reales de cada petición al portal.
  2. El perfil coincide con los valores por defecto de XuperConfig de la app
     (builds, appId, hosts y clave).
  3. El perfil publicado en GitHub Pages coincide con XuperConfig y con el
     perfil verificado.
  4. Cadena completa contra el portal (o solo config/get con --fast) y stream.

Nunca escribe nada: solo lee el perfil y sondea el portal con un terminal
desechable.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request

import portal_client as pc
from portal_client import Candidate, PortalClient, PortalError

DEFAULT_PROFILE_URL = "https://akiro9982.github.io/xuper-profile/profile.json"
UUID_V4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.I,
)
HEX32_RE = re.compile(r"^[0-9a-f]{32}$", re.I)

# Valores por defecto de XuperConfig (Xuper-KMP v0.3.5, commit 7c3896d).
# Si la app cambia XuperConfig, actualizar esta tabla.
XUPER_CONFIG = {
    "apkVer": "49920",
    "apkVersion": "49920",
    "appId": "com.android.msandroid",
    "spkgVer": "2024-12-06 10:43:45_33_13_",
    "sysVersion": "2024-12-06 10:43:45_33_13_",
    "reserve1": "583442714b345572434a4d5769637461545a735936413d3d",
    "hosts": [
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
    ],
    "registrationHost": "brkhzs.udigkkrc.com",
    "portalKey": "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b",
    "registrationKey": "db5ddfdb869cff5e1beffe1cd37fdadb4f7fdfcdde69dd5b",
}

CAMPOS_CONEXION = (
    "apkVer", "apkVersion", "appId", "hosts", "portalKey",
    "registrationHost", "registrationKey", "spkgVer", "sysVersion",
)
CAMPOS_SECRETOS = {"portalKey", "registrationKey", "reserve1"}


def _mostrar(campo: str, valor) -> str:
    if campo in CAMPOS_SECRETOS:
        texto = str(valor or "")
        return (texto[:8] + "…") if texto else "(vacío)"
    return repr(valor)


def validar_cabeceras(headers: dict) -> list[str]:
    """Errores de las cabeceras obligatorias del portal (vacío = correctas)."""
    errores: list[str] = []
    trace = headers.get("X-Request-Trace")
    meta = headers.get("X-Client-Meta")
    trace_ok = False
    if not trace:
        errores.append("falta X-Request-Trace")
    elif not UUID_V4_RE.match(str(trace)):
        errores.append("X-Request-Trace no es un UUID v4 válido")
    else:
        trace_ok = True
    if not meta:
        errores.append("falta X-Client-Meta")
    elif trace_ok:
        esperado = hashlib.md5((str(trace) + pc.CLIENT_META_SALT).encode()).hexdigest()
        if not HEX32_RE.match(str(meta)) or str(meta).lower() != esperado:
            errores.append("X-Client-Meta no es md5(traceId + sal)")
    return errores


def comprobar_cabeceras(cand: Candidate) -> list[str]:
    """Comprueba que el cliente genere las cabeceras y que la traza sea nueva."""
    errores: list[str] = []
    try:
        h1 = cand.headers()
        h2 = cand.headers()
    except Exception as e:
        return [f"no se pudieron construir las cabeceras: {type(e).__name__}: {e}"]
    errores += [f"1ª petición: {e}" for e in validar_cabeceras(h1)]
    errores += [f"2ª petición: {e}" for e in validar_cabeceras(h2)]
    t1, t2 = h1.get("X-Request-Trace"), h2.get("X-Request-Trace")
    if t1 and t1 == t2:
        errores.append("X-Request-Trace se repite: debe ser un UUID v4 nuevo por petición")
    for campo in ("apk", "apkVer"):
        if not h1.get(campo):
            errores.append(f"falta la cabecera {campo}")
    return errores


def perfil_efectivo(profile: dict) -> dict:
    """Valores que la app usará tras aplicar el perfil sobre XuperConfig.

    Replica PortalProfile.applyTo: un campo ausente o vacío conserva el valor
    por defecto de XuperConfig; si hay hosts y no hay registrationHost, el
    registro usa el primer host; portalKey cae a portalKeys[0].
    """
    exp = XUPER_CONFIG
    eff = {
        "apkVer": exp["apkVer"],
        "apkVersion": exp["apkVersion"],
        "appId": exp["appId"],
        "spkgVer": exp["spkgVer"],
        "sysVersion": exp["sysVersion"],
        "reserve1": exp["reserve1"],
        "hosts": list(exp["hosts"]),
        "registrationHost": exp["registrationHost"],
        "portalKey": exp["portalKey"],
        "registrationKey": exp["registrationKey"],
    }

    def texto(campo: str):
        valor = profile.get(campo)
        return valor.strip() if isinstance(valor, str) and valor.strip() else None

    for campo in ("apkVer", "apkVersion", "appId", "spkgVer", "sysVersion", "reserve1"):
        if texto(campo):
            eff[campo] = texto(campo)
    key = texto("portalKey")
    if not key:
        key = next((k.strip() for k in (profile.get("portalKeys") or [])
                    if isinstance(k, str) and k.strip()), None)
    if key:
        eff["portalKey"] = key
    if texto("registrationKey"):
        eff["registrationKey"] = texto("registrationKey")
    hosts = [h.strip() for h in (profile.get("hosts") or [])
             if isinstance(h, str) and h.strip()]
    if hosts:
        eff["hosts"] = hosts
        if not texto("registrationHost"):
            eff["registrationHost"] = hosts[0]
    if texto("registrationHost"):
        eff["registrationHost"] = texto("registrationHost")
    return eff


def comparar_con_xuperconfig(profile: dict, expected: dict | None = None) -> list[str]:
    """Diferencias entre el perfil efectivo y los valores de XuperConfig."""
    expected = expected or XUPER_CONFIG
    eff = perfil_efectivo(profile)
    diffs: list[str] = []
    for campo in (*CAMPOS_CONEXION, "reserve1"):
        if eff[campo] != expected[campo]:
            if campo == "hosts":
                diffs.append(f"hosts: perfil={eff[campo]} app={expected[campo]}")
            else:
                diffs.append(f"{campo}: perfil={_mostrar(campo, eff[campo])} "
                             f"app={_mostrar(campo, expected[campo])}")
    return diffs


def comparar_perfiles(verificado: dict, publicado: dict) -> list[str]:
    """Diferencias de conexión entre el perfil verificado y el publicado."""
    a, b = perfil_efectivo(verificado), perfil_efectivo(publicado)
    diffs: list[str] = []
    for campo in CAMPOS_CONEXION:
        if a[campo] != b[campo]:
            if campo == "hosts":
                diffs.append(f"hosts: verificado={a[campo]} publicado={b[campo]}")
            else:
                diffs.append(f"{campo}: verificado={_mostrar(campo, a[campo])} "
                             f"publicado={_mostrar(campo, b[campo])}")
    return diffs


def load_url(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def load_source(args) -> dict:
    if args.url:
        return load_url(args.url)
    with open(args.profile, encoding="utf-8") as f:
        return json.load(f)


def _misma_url(a: str, b: str) -> bool:
    return a.strip().rstrip("/") == b.strip().rstrip("/")


def load_published(args, loaded: dict) -> tuple[dict, bool]:
    """Devuelve (perfil publicado, si es el mismo que el perfil cargado)."""
    if args.url and _misma_url(args.url, args.pages_url):
        return loaded, True
    return load_url(args.pages_url), False


class Resultado:
    """Contadores y salida uniforme de las comprobaciones."""

    def __init__(self):
        self.fallos = 0
        self.pasajeros = 0
        self.omitidas = 0

    def ok(self, nombre: str, detalle: str = "") -> None:
        print(f"OK: {nombre}" + (f" — {detalle}" if detalle else ""))

    def fallo(self, nombre: str, detalle: str = "", pasajero: bool = False) -> None:
        print(f"FALLO: {nombre}" + (f" — {detalle}" if detalle else ""))
        if pasajero:
            self.pasajeros += 1
        else:
            self.fallos += 1

    def omitida(self, nombre: str, detalle: str = "") -> None:
        print(f"FALLO (omitida): {nombre}" + (f" — {detalle}" if detalle else ""))
        self.omitidas += 1

    def exit_code(self) -> int:
        if self.fallos:
            print(f"RESULTADO: FALLO ({self.fallos} comprobaciones fallidas)")
            return 1
        if self.pasajeros:
            print(f"RESULTADO: INCONCLUSO ({self.pasajeros} fallos pasajeros)")
            return 3
        if self.omitidas:
            print(f"RESULTADO: INCOMPLETO ({self.omitidas} comprobaciones omitidas)")
            return 2
        print("RESULTADO: OK (todas las comprobaciones se ejecutaron y pasaron)")
        return 0


def _auditar_http(orig, auditoria: dict):
    """Envuelve _http_full para comprobar las cabeceras de cada petición real."""
    def _wrapped(method, url, headers, body=None, timeout=30):
        if "/api/portalCore/" in url:
            auditoria["peticiones"] += 1
            errores = validar_cabeceras(headers or {})
            if errores:
                auditoria["errores"].append(f"{url}: " + "; ".join(errores))
            traza = (headers or {}).get("X-Request-Trace")
            if traza in auditoria["trazas"]:
                auditoria["errores"].append(
                    f"{url}: X-Request-Trace repetido en peticiones reales")
            auditoria["trazas"].append(traza)
        return orig(method, url, headers, body, timeout)
    return _wrapped


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Verifica un perfil del portal contra el portal real")
    origen = ap.add_mutually_exclusive_group(required=True)
    origen.add_argument("--profile", help="ruta a profile.json")
    origen.add_argument("--url", help="URL publicada de profile.json (Pages)")
    ap.add_argument("--pages-url", default=DEFAULT_PROFILE_URL,
                    help="URL del perfil publicado que usa la app (GitHub Pages)")
    ap.add_argument("--fast", action="store_true", help="solo la sonda config/get")
    ap.add_argument("--no-stream", action="store_true", help="omite la comprobación de stream")
    ap.add_argument("--min-channels", type=int, default=500)
    ap.add_argument("--spacing", type=float, default=2.0,
                    help="segundos entre peticiones (anti-Cloudflare)")
    ap.add_argument("--verbose", action="store_true", help="muestra detalle adicional")
    args = ap.parse_args(argv)

    res = Resultado()
    try:
        profile = load_source(args)
        res.ok("carga del perfil", f"origen={args.url or args.profile}")
    except Exception as e:
        res.fallo("carga del perfil", f"{type(e).__name__}: {e}")
        res.omitida("cabeceras obligatorias del portal", "perfil ilegible")
        res.omitida("perfil coincide con XuperConfig de la app", "perfil ilegible")
        res.omitida("perfil publicado coincide con XuperConfig", "perfil ilegible")
        res.omitida("cadena completa contra el portal", "perfil ilegible")
        res.omitida("stream /live/<playCode>.m3u8", "perfil ilegible")
        return res.exit_code()

    cand = Candidate.from_profile(profile)
    print(f"perfil: apkVer={cand.apk_ver} apkVersion={cand.apk_version} "
          f"appId={cand.app_id} clave={cand.portal_key[:8]}… hosts={len(cand.hosts)}")
    if args.verbose:
        print(f"verbose: hosts={cand.hosts} registrationHost={cand.registration_host}")

    # 1. Cabeceras obligatorias que genera el cliente.
    errores_cabeceras = comprobar_cabeceras(cand)
    if errores_cabeceras:
        res.fallo("cabeceras obligatorias del portal", "; ".join(errores_cabeceras))
    else:
        res.ok("cabeceras obligatorias del portal",
               "X-Request-Trace UUID v4 nuevo por petición y X-Client-Meta = md5(trace+sal)")

    # 2. El perfil bajo prueba debe coincidir con XuperConfig de la app.
    diffs_app = comparar_con_xuperconfig(profile)
    if diffs_app:
        res.fallo("perfil coincide con XuperConfig de la app", "; ".join(diffs_app))
    else:
        res.ok("perfil coincide con XuperConfig de la app",
               f"apkVer/apkVersion={XUPER_CONFIG['apkVer']}, appId={XUPER_CONFIG['appId']}, "
               f"hosts={len(XUPER_CONFIG['hosts'])}, clave prefijo "
               f"{XUPER_CONFIG['portalKey'][:8]}…")

    # 3. El perfil publicado (Pages) debe coincidir con XuperConfig y con el verificado.
    try:
        publicado, mismo_origen = load_published(args, profile)
    except Exception as e:
        res.fallo("perfil publicado coincide con XuperConfig",
                  f"no se pudo leer {args.pages_url}: {type(e).__name__}: {e}")
    else:
        diffs_pub = comparar_con_xuperconfig(publicado)
        if not mismo_origen:
            diffs_pub += comparar_perfiles(profile, publicado)
        if diffs_pub:
            res.fallo("perfil publicado coincide con XuperConfig", "; ".join(diffs_pub))
        else:
            res.ok("perfil publicado coincide con XuperConfig",
                   f"{args.pages_url}" + (" (mismo origen)" if mismo_origen else ""))

    # 4. Portal: cadena completa (o sonda rápida) y auditoría de cabeceras reales.
    auditoria = {"peticiones": 0, "errores": [], "trazas": []}
    if errores_cabeceras:
        res.omitida("cadena completa contra el portal",
                    "no ejecutada: cabeceras obligatorias inválidas")
        res.omitida("stream /live/<playCode>.m3u8", "no ejecutada: cabeceras inválidas")
        res.omitida("cabeceras en peticiones reales", "no se hizo ninguna petición")
        return res.exit_code()

    client = PortalClient(cand, spacing=args.spacing)
    orig_http = pc._http_full
    pc._http_full = _auditar_http(orig_http, auditoria)
    try:
        if args.fast:
            ok = client.config_get_ok()
            if ok:
                res.ok("sonda config/get", "respuesta 200 con data descifrable")
            else:
                res.fallo("sonda config/get",
                          "sin respuesta 200 válida (clave/build/host no aceptados)")
            res.omitida("cadena completa contra el portal",
                        "modo --fast: no se ejecutó")
            res.omitida("stream /live/<playCode>.m3u8", "modo --fast: no se ejecutó")
        else:
            try:
                summary = client.verify_full(min_channels=args.min_channels,
                                             check_stream=not args.no_stream)
            except PortalError as e:
                if e.transient:
                    res.fallo("cadena completa contra el portal",
                              f"INCONCLUSO: {e.code} {e.message}", pasajero=True)
                else:
                    res.fallo("cadena completa contra el portal",
                              f"{e.code} {e.message}")
                res.omitida("stream /live/<playCode>.m3u8",
                            "no ejecutada por el fallo anterior")
            except Exception as e:
                res.fallo("cadena completa contra el portal",
                          f"excepción inesperada: {type(e).__name__}: {e}")
                res.omitida("stream /live/<playCode>.m3u8",
                            "no ejecutada por el fallo anterior")
            else:
                res.ok("cadena completa contra el portal",
                       json.dumps(summary, ensure_ascii=False))
                if args.no_stream:
                    res.omitida("stream /live/<playCode>.m3u8",
                                "--no-stream: no se comprobó")
                elif summary.get("stream") is True:
                    res.ok("stream /live/<playCode>.m3u8", "200 con #EXTM3U")
                else:
                    res.fallo("stream /live/<playCode>.m3u8",
                              "verify_full no devolvió stream=true")
    finally:
        pc._http_full = orig_http

    # 5. Auditoría de las cabeceras realmente enviadas.
    if auditoria["peticiones"] == 0:
        res.omitida("cabeceras en peticiones reales",
                    "no se hizo ninguna petición al portal")
    elif auditoria["errores"]:
        res.fallo("cabeceras en peticiones reales",
                  "; ".join(auditoria["errores"][:5]))
    else:
        res.ok("cabeceras en peticiones reales",
               f"{auditoria['peticiones']} peticiones, todas con X-Request-Trace nuevo "
               f"y X-Client-Meta válido")
    if args.verbose:
        print(f"verbose: peticiones al portal={auditoria['peticiones']} "
              f"trazas únicas={len(set(auditoria['trazas']))}")
    return res.exit_code()


if __name__ == "__main__":
    sys.exit(main())

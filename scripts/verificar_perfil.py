#!/usr/bin/env python3
"""Canario: verifica un perfil contra el portal real.

Uso:
  python scripts/verificar_perfil.py --profile profile.json
  python scripts/verificar_perfil.py --url https://akiro9982.github.io/xuper-profile/profile.json
  python scripts/verificar_perfil.py --profile profile.json --fast   # solo config/get

Salida: 0 = perfil válido · 1 = inválido (el mensaje dice en qué paso y con qué código)
· 3 = no concluyente por error pasajero (portal100024, red o HTTP 5xx; reintentar).
Nunca escribe nada: solo lee el perfil y sondea el portal con un terminal desechable.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

from portal_client import Candidate, PortalClient, PortalError


def load_profile(args) -> dict:
    if args.url:
        with urllib.request.urlopen(args.url, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    with open(args.profile, encoding="utf-8") as f:
        return json.load(f)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Verifica un perfil del portal contra el portal real")
    ap.add_argument("--profile", help="ruta a profile.json")
    ap.add_argument("--url", help="URL publicada de profile.json (Pages)")
    ap.add_argument("--fast", action="store_true", help="solo la sonda config/get")
    ap.add_argument("--no-stream", action="store_true", help="omite la comprobación de stream")
    ap.add_argument("--min-channels", type=int, default=500)
    ap.add_argument("--spacing", type=float, default=2.0, help="segundos entre peticiones (anti-Cloudflare)")
    args = ap.parse_args()

    profile = load_profile(args)
    cand = Candidate.from_profile(profile)
    print(f"perfil: apkVer={cand.apk_ver} apkVersion={cand.apk_version} appId={cand.app_id} "
          f"clave={cand.portal_key[:8]}… hosts={cand.hosts}")
    client = PortalClient(cand, spacing=args.spacing)

    if args.fast:
        ok = client.config_get_ok()
        print("config/get: " + ("200 OK" if ok else "sin respuesta 200 (clave/build/host no aceptados)"))
        return 0 if ok else 1

    try:
        summary = client.verify_full(min_channels=args.min_channels,
                                     check_stream=not args.no_stream)
    except PortalError as e:
        if e.transient:
            print(f"INCONCLUSO (fallo pasajero): {e.code} {e.message}")
            return 3
        print(f"FALLO: {e.code} {e.message}")
        return 1
    except Exception as e:  # red, timeout, JSON roto…
        print(f"FALLO: excepción inesperada: {type(e).__name__}: {e}")
        return 1
    print("OK: " + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

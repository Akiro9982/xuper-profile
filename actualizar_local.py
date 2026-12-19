#!/usr/bin/env python3
"""Ejecutor local del flujo de actualización del perfil (Windows).

Hace todo el proceso en el PC:
 1. Ejecuta ``scripts/actualizar_perfil.py --source mihogar --fallback-market``.
 2. Traduce el código de salida a un resumen corto en español.
 3. Si profile.json cambió y quedó verificado, hace commit y push a main.
    Si solo cambió state.json, publica solo el estado.
    Si no cambió nada, no hace commit.

Códigos de salida de scripts/actualizar_perfil.py:
  0 = verificado o sin cambios
  1 = fallo determinista (revisar consola)
  2 = APK sin material nuevo
  3 = fallo pasajero (red/región); se reintenta en la próxima ejecución

Uso (doble clic en actualizar_local.bat, o):
  python actualizar_local.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "scripts" / "actualizar_perfil.py"
PROFILE = "profile.json"
STATE = "state.json"


def run_git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def changed(path: str) -> bool:
    """True si el archivo tiene cambios (modificado o nuevo) en git."""
    r = run_git("status", "--porcelain", "--", path)
    return bool(r.stdout.strip())


def read_status() -> str:
    try:
        data = json.loads((ROOT / STATE).read_text(encoding="utf-8"))
        return str((data.get("mihogar") or {}).get("status") or "actualizado")
    except Exception:
        return "actualizado"


def git_identity_args() -> list[str]:
    """Usa la identidad configurada de git; si falta, una identidad local."""
    args: list[str] = []
    name = run_git("config", "user.name", check=False).stdout.strip()
    email = run_git("config", "user.email", check=False).stdout.strip()
    if not name:
        args += ["-c", "user.name=xuper-local"]
    if not email:
        args += ["-c", "user.email=xuper-local@users.noreply.github.com"]
    return args


def commit_and_push(files: list[str], message: str) -> bool:
    branch = run_git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch != "main":
        print(f"AVISO: la rama actual es '{branch}', no 'main'. No se hace commit ni push.")
        return False
    try:
        run_git("add", "--", *files)
        run_git(*git_identity_args(), "commit", "-m", message)
        print(f"Commit hecho: {message}")
        run_git("push", "origin", "main")
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        print(f"ERROR: git falló al publicar en main. {detail}")
        return False
    print("Push a main completado.")
    return True


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    os.chdir(ROOT)

    if not SCRIPT.exists():
        print("ERROR: no se encontró scripts/actualizar_perfil.py en la carpeta del proyecto.")
        return 1

    try:
        import Crypto  # noqa: F401  (pycryptodome, en requirements.txt)
    except Exception:
        print("ERROR: falta la dependencia pycryptodome.")
        print("Ejecuta una vez en esta carpeta:  pip install -r requirements.txt")
        return 1

    print("== Actualización local del perfil ==")
    print("Ejecutando detección, extracción y verificación…")
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--source", "mihogar", "--fallback-market"],
            cwd=str(ROOT),
            env=env,
        )
    except KeyboardInterrupt:
        print("\nCancelado por el usuario.")
        return 130
    except Exception as e:
        print(f"ERROR: no se pudo ejecutar el script: {type(e).__name__}: {e}")
        return 1

    rc = proc.returncode
    profile_changed = changed(PROFILE)
    state_changed = changed(STATE)

    print("\n== Resumen ==")
    if rc == 0:
        if profile_changed:
            print("Resultado: perfil nuevo verificado contra el portal y escrito en profile.json.")
            print("Publicando cambios en main…")
            files = [PROFILE] + ([STATE] if state_changed else [])
            if commit_and_push(files, "perfil: actualización automática verificada contra el portal"):
                print("Listo: profile.json actualizado y publicado en main.")
                return 0
            print("El perfil local quedó actualizado, pero la publicación en main falló.")
            return 1
        if state_changed:
            status = read_status()
            print(f"Resultado: perfil verificado sin cambios (estado: {status}).")
            print("Publicando solo el estado en main…")
            if commit_and_push([STATE], f"estado: huella de Mi Hogar actualizada ({status})"):
                print("Listo: estado actualizado y publicado en main.")
                return 0
            print("El estado local quedó actualizado, pero la publicación en main falló.")
            return 1
        print("Resultado: perfil verificado, sin cambios. No se tocó nada.")
        return 0

    if rc == 2:
        print("Resultado: el APK nuevo no tiene material nuevo (claves conocidas o retiradas).")
        print("No se modificó profile.json.")
        if state_changed:
            status = read_status()
            print("Guardando el estado de la huella en main…")
            if commit_and_push([STATE], f"estado: huella de Mi Hogar descartada ({status})"):
                print("Listo: estado publicado en main.")
                return 0
        return 0

    if rc == 3:
        print("Resultado: fallo pasajero (red o región del portal).")
        print("No se modificó profile.json. Se reintentará en la próxima ejecución.")
        return 0

    print("Resultado: fallo determinista. No se modificó profile.json.")
    print("Revisa el mensaje de arriba para ver el diagnóstico.")
    if state_changed:
        status = read_status()
        print("Guardando el estado del rechazo en main…")
        if commit_and_push([STATE], f"estado: huella de Mi Hogar descartada ({status})"):
            print("Listo: estado publicado en main.")
    return 1


if __name__ == "__main__":
    sys.exit(main())

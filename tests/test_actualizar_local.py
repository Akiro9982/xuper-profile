"""Tests de la detección de git en actualizar_local.py."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import actualizar_local as al  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_cache(monkeypatch):
    monkeypatch.setattr(al, "_GIT_CACHE", [])


def test_find_git_from_path(monkeypatch):
    monkeypatch.setattr(al.shutil, "which", lambda name: r"C:\Custom\Git\cmd\git.exe")
    assert al.find_git() == r"C:\Custom\Git\cmd\git.exe"
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout=" M profile.json\n", stderr="")

    monkeypatch.setattr(al.subprocess, "run", fake_run)
    assert al.changed("profile.json") is True
    cmd, kw = calls[0]
    assert cmd[0] == r"C:\Custom\Git\cmd\git.exe"
    assert Path(kw["cwd"]) == ROOT


def test_find_git_from_common_path(monkeypatch, tmp_path):
    monkeypatch.setattr(al.shutil, "which", lambda name: None)
    fake = tmp_path / "git.exe"
    fake.write_text("", encoding="utf-8")
    monkeypatch.setattr(al, "common_git_paths",
                        lambda: [str(tmp_path / "no_existe.exe"), str(fake)])
    assert al.find_git() == str(fake)


def test_find_git_missing_prints_message_without_traceback(monkeypatch, capsys):
    monkeypatch.setattr(al.shutil, "which", lambda name: None)
    monkeypatch.setattr(al, "common_git_paths", lambda: [])
    monkeypatch.setattr(al.Path, "exists", lambda self: True)  # SCRIPT existe
    monkeypatch.setattr(al.subprocess, "run",
                        lambda *a, **kw: subprocess.CompletedProcess(a, 0))
    monkeypatch.setattr(al, "SCRIPT", ROOT / "actualizar_local.py")
    assert al.find_git() is None
    assert al.main() == 0
    out = capsys.readouterr().out
    assert "no se encontró git.exe" in out
    assert "Traceback" not in out


def test_run_git_raises_git_not_found(monkeypatch):
    monkeypatch.setattr(al, "find_git", lambda: None)
    with pytest.raises(al.GitNotFound):
        al.run_git("status")

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "hoploom_bootstrap",
    Path(__file__).resolve().parents[1] / "scripts" / "bootstrap.py",
)
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


@pytest.fixture()
def runtime(tmp_path, monkeypatch):
    target = tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    state = {"calls": [], "legacy": False, "fail_install": False}

    def run(argv, **kwargs):
        state["calls"].append(argv)
        if "venv" in argv:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        if "-c" in argv and "distribution('ssh-server-manager')" in argv[-1]:
            return type("Result", (), {"returncode": int(state["legacy"]), "stderr": ""})()
        if "-c" in argv and "sys.prefix" in argv[-1]:
            return type("Result", (), {"returncode": 0, "stderr": ""})()
        return type("Result", (), {"returncode": int(state["fail_install"] and "install" in argv), "stderr": ""})()

    monkeypatch.setattr(bootstrap, "_run", run)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: "/tools/uv")
    return tmp_path, target, state


@pytest.mark.parametrize("dev", [False, True])
def test_uv_bootstrap_targets_the_checkout_and_dev_is_opt_in(runtime, dev):
    root, target, state = runtime
    assert bootstrap.bootstrap(root, dev=dev, python="3.13") == 0
    assert state["calls"][0] == [
        "/tools/uv", "venv", "--no-project", "--no-config", "--python", "3.13", str(root / ".venv")
    ]
    install = next(argv for argv in state["calls"] if "install" in argv)
    assert install[-1] == (f"{root}[test]" if dev else str(root))
    assert install[install.index("--python") + 1] == str(target)
    assert "check" in state["calls"][-1]


def test_broken_environment_is_preserved_when_rebuilt(runtime):
    root, target, state = runtime
    target.parent.mkdir(parents=True)
    target.write_text("old")
    assert bootstrap.bootstrap(root, rebuild=True) == 0
    assert target.read_text() != "old"
    archives = list(root.glob(".venv.broken-*"))
    assert len(archives) == 1
    assert bootstrap._python_path(archives[0]).read_text() == "old"


def test_incomplete_environment_is_not_deleted_without_rebuild(runtime):
    root, target, state = runtime
    (root / ".venv").mkdir()
    evidence = root / ".venv" / "diagnostic"
    evidence.write_text("preserve me")
    assert bootstrap.bootstrap(root) == 1
    assert evidence.read_text() == "preserve me"
    assert not state["calls"]


def test_explicit_uv_does_not_fall_back_when_missing(runtime, monkeypatch):
    root, target, state = runtime
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: None)
    assert bootstrap.bootstrap(root, installer="uv") == 1
    assert not state["calls"]

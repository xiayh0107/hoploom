from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from ssh_server_manager import cli, dependencies as deps


@pytest.fixture()
def machine(tmp_path, monkeypatch):
    state = {
        "system": "Linux",
        "tools": {name: f"/tools/{name}" for name in ("ssh", "sftp", "ssh-keygen")},
        "python": {"ok": True, "runtime_usable": True, "missing_modules": [], "dependency_check": "passed", "venv": True},
        "capabilities": {
            name: {"ok": False, "message": f"{name} unavailable"}
            for name in ("mount", "mosh", "geoip")
        },
    }
    monkeypatch.setattr(deps.platform, "system", lambda: state["system"])
    monkeypatch.setattr(deps.shutil, "which", lambda name: state["tools"].get(name))
    monkeypatch.setattr(deps, "source_root", lambda: None)
    monkeypatch.setattr(deps, "environment_python", lambda: tmp_path / "runtime" / "python")
    monkeypatch.setattr(deps, "probe_python", lambda *args: state["python"].copy())
    monkeypatch.setattr(deps, "_capability", lambda feature: state["capabilities"][feature].copy())
    monkeypatch.setattr(deps, "_distribution", lambda: {})
    monkeypatch.setattr(deps, "_is_root", lambda: False)
    return state


def test_default_plan_is_read_only_and_does_not_open_database(machine, monkeypatch, capsys):
    def forbidden_database(*args, **kwargs):
        pytest.fail("dependency planning must not open the host database")

    monkeypatch.setattr(cli, "Database", forbidden_database)
    assert cli.main(["deps", "plan", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["features"] == ["core"]
    assert report["ready"] is True
    assert report["items"][0]["steps"] == []


@pytest.mark.parametrize(
    ("system", "manager", "feature", "package"),
    [
        ("Darwin", "brew", "mosh", "mosh"),
        ("Darwin", "brew", "mount", "gromgit/fuse/sshfs-mac"),
        ("Linux", "apt-get", "mount", "sshfs"),
        ("Linux", "dnf", "mount", "fuse-sshfs"),
        ("Linux", "dnf", "mosh", "mosh"),
        ("Linux", "apt-get", "core", "openssh-client"),
    ],
)
def test_plan_selects_platform_recipe(machine, monkeypatch, system, manager, feature, package):
    machine["system"] = system
    machine["tools"].update({manager: f"/tools/{manager}", "sudo": "/tools/sudo", "brew": "/tools/brew"})
    if feature == "core":
        machine["tools"].pop("ssh")
    if system == "Darwin" and feature == "mount":
        monkeypatch.setattr("ssh_server_manager.mounts._macfuse_installed", lambda: True)
    if system == "Linux":
        distro = {"ID": "ubuntu" if manager == "apt-get" else "fedora"}
        monkeypatch.setattr(deps, "_distribution", lambda: distro)
    item = deps.plan_dependencies([feature])["items"][0]
    assert item["status"] == "installable"
    assert item["steps"][0]["argv"][-1] == package
    if system == "Linux":
        assert item["steps"][0]["argv"][:2] == ["/tools/sudo", "-n"]


def test_linux_distribution_prevents_guessing_between_package_managers(machine, monkeypatch):
    machine["tools"].update({"apt-get": "/tools/apt-get", "dnf": "/tools/dnf", "sudo": "/tools/sudo"})
    monkeypatch.setattr(deps, "_distribution", lambda: {})
    item = deps.plan_dependencies(["mosh"])["items"][0]
    assert item["status"] == "needs_attention"
    assert item["steps"][0]["automatic"] is False


def test_windows_mosh_is_explicitly_unsupported(machine):
    machine["system"] = "Windows"
    machine["tools"]["mosh"] = "/tools/mosh"
    item = deps.plan_dependencies(["mosh"])["items"][0]
    assert item["status"] == "unsupported"
    assert item["steps"] == []


def test_geoip_requires_user_data_instead_of_guessing_a_download(machine):
    item = deps.plan_dependencies(["geoip"])["items"][0]
    assert item["status"] == "needs_attention"
    assert item["steps"][0]["automatic"] is False
    assert "local CIDR CSV" in item["steps"][0]["message"]


def test_mmdb_reader_uses_the_owned_environment(machine, monkeypatch, tmp_path):
    machine["capabilities"]["geoip"].update(backend="mmdb")
    machine["tools"]["uv"] = "/tools/uv"
    monkeypatch.setattr(deps.sys, "prefix", str(tmp_path / "venv"))
    monkeypatch.setattr(deps.sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(deps, "environment_python", lambda: tmp_path / "venv" / "bin" / "python")
    item = deps.plan_dependencies(["geoip"])["items"][0]
    assert item["status"] == "installable"
    assert item["steps"][0]["argv"][-1] == "geoip2"
    assert item["steps"][0]["argv"][0] == "/tools/uv"


def test_core_plan_recommends_rebuild_for_a_broken_source_environment(machine, monkeypatch, tmp_path):
    (tmp_path / ".venv").mkdir()
    machine["python"].update(ok=False, runtime_usable=False)
    monkeypatch.setattr(deps, "source_root", lambda: tmp_path)
    item = deps.plan_dependencies(["core"])["items"][0]
    assert item["status"] == "installable"
    assert "--rebuild" in item["steps"][0]["argv"]


def test_install_rechecks_after_one_noninteractive_step(machine, monkeypatch):
    machine["system"] = "Darwin"
    machine["tools"]["brew"] = "/tools/brew"
    calls = []

    def installer(argv, **kwargs):
        calls.append(argv)
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["env"]["PIP_NO_INPUT"] == "1"
        assert kwargs["env"]["HOMEBREW_NO_SUDO"] == "1"
        machine["capabilities"]["mosh"]["ok"] = True
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(deps, "run_installer", installer)
    result = deps.install_dependencies(["mosh"])
    assert result["ok"] is True
    assert result["ready"] is True
    assert len(calls) == 1


@pytest.mark.parametrize("failure,error", [("privilege", "needs_privilege"), ("timeout", "timeout"), ("network", "install_failed")])
def test_install_failures_are_bounded_and_do_not_echo_stderr(machine, monkeypatch, failure, error):
    machine["system"] = "Darwin"
    machine["tools"]["brew"] = "/tools/brew"
    secret = "fixture-index-token-do-not-expose"

    def failed(argv, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=secret)
        suffix = " a password is required" if failure == "privilege" else ""
        return SimpleNamespace(returncode=1, stderr=secret + suffix)

    monkeypatch.setattr(deps, "run_installer", failed)
    result = deps.install_dependencies(["mosh"], timeout=1)
    assert result["ok"] is False
    assert result["items"][0]["error_code"] == error
    assert secret not in json.dumps(result)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group fixture")
def test_timed_out_installer_stops_its_child_process(tmp_path):
    marker = tmp_path / "child-finished"
    child = "import pathlib,sys,time; time.sleep(2); pathlib.Path(sys.argv[1]).touch()"
    parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]); time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        deps.run_installer(
            [sys.executable, "-c", parent, child, str(marker)],
            timeout=1,
            capture_output=True,
        )
    time.sleep(1.2)
    assert not marker.exists()


def test_invalid_feature_and_timeout_are_rejected(machine):
    with pytest.raises(ValueError, match="Unknown"):
        deps.plan_dependencies(["curl | sh"])
    with pytest.raises(ValueError, match="timeout"):
        deps.install_dependencies(timeout=0)

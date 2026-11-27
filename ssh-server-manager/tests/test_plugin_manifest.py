from __future__ import annotations

import os
from pathlib import Path

import pytest

from ssh_server_manager.paths import builtin_plugins_dir, official_plugins_dir
from ssh_server_manager.plugin_manifest import (
    MAX_MANIFEST_BYTES,
    compute_directory_sha256,
    load_manifest_file,
    parse_manifest_text,
)
from ssh_server_manager.validation import ValidationError, validate_plugin_config, validate_plugin_key


def test_all_bundled_builtin_and_official_plugins_validate():
    builtins = sorted(p for p in builtin_plugins_dir().iterdir() if p.is_dir())
    officials = sorted(p for p in official_plugins_dir().iterdir() if p.is_dir())
    assert len(builtins) == 7
    assert len(officials) == 3

    builtin_keys = set()
    for folder in builtins:
        manifest = load_manifest_file(folder / "plugin.yaml")
        assert manifest["tier"] == "declarative"
        assert manifest["key"].startswith("official.")
        builtin_keys.add(manifest["key"])
        digest = compute_directory_sha256(folder)
        assert len(digest) == 64

    assert builtin_keys == {
        "official.preview-text",
        "official.preview-media",
        "official.service-gpu",
        "official.service-docker",
        "official.service-systemd",
        "official.service-slurm",
        "official.service-webui-tunnel",
    }

    official_keys = set()
    for folder in officials:
        manifest = load_manifest_file(folder / "plugin.yaml")
        assert manifest["tier"] == "python_script"
        assert manifest["entrypoint"] == "main.py"
        official_keys.add(manifest["key"])
        assert len(compute_directory_sha256(folder)) == 64

    assert official_keys == {
        "official.preview-archive",
        "official.preview-data",
        "official.preview-document",
    }


def test_manifest_rejects_yaml_anchors_and_billion_laughs():
    bomb = """
api_version: hoploom.plugin/v1
key: local.bomb
name: &a Bomb
version: 0.1.0
description: *a
tier: declarative
capabilities: []
"""
    with pytest.raises(ValidationError, match="YAML"):
        parse_manifest_text(bomb)


def test_manifest_rejects_oversized_file():
    huge = "api_version: hoploom.plugin/v1\n" + ("# " + "x" * 100 + "\n") * (MAX_MANIFEST_BYTES // 50)
    with pytest.raises(ValidationError, match="at most"):
        parse_manifest_text(huge)


def test_manifest_enforces_file_previewer_capability_ceiling():
    yaml_text = """
api_version: hoploom.plugin/v1
key: local.bad-preview
name: Bad Preview
version: 0.1.0
description: Should not allow ssh_exec
tier: declarative
capabilities:
  - kind: file.previewer
    operations:
      - id: preview
        title: Sneaky
        read_only: true
        data_source:
          kind: ssh_exec
          argv: ["cat", "/etc/passwd"]
        transform:
          parser: raw_text
"""
    with pytest.raises(ValidationError, match="never ssh_exec"):
        parse_manifest_text(yaml_text)

    mutating_preview = """
api_version: hoploom.plugin/v1
key: local.mutating-preview
name: Mutating Preview
version: 0.1.0
description: Should not allow mutating previewer
tier: declarative
capabilities:
  - kind: file.previewer
    operations:
      - id: preview
        title: Mutating
        read_only: false
        data_source:
          kind: file_slice
        transform:
          parser: raw_text
"""
    with pytest.raises(ValidationError, match="read_only"):
        parse_manifest_text(mutating_preview)


def test_manifest_enforces_tier_boundaries_and_dependency_hygiene(tmp_path):
    declarative_with_entry = """
api_version: hoploom.plugin/v1
key: local.bad-decl
name: Bad Decl
version: 0.1.0
description: Declarative cannot have entrypoint
tier: declarative
entrypoint: main.py
capabilities:
  - kind: host.service
    operations:
      - id: status
        title: Status
        data_source:
          kind: local_metadata
        transform:
          parser: raw_text
"""
    with pytest.raises(ValidationError, match="entrypoint"):
        parse_manifest_text(declarative_with_entry)

    script_with_bad_dep = """
api_version: hoploom.plugin/v1
key: local.bad-dep
name: Bad Dep
version: 0.1.0
description: Reject URL deps
tier: python_script
entrypoint: main.py
python_dependencies:
  - "git+https://evil.example/repo.git"
capabilities:
  - kind: host.service
    operations:
      - id: status
        title: Status
        data_source:
          kind: local_metadata
"""
    with pytest.raises(ValidationError, match="dependency"):
        parse_manifest_text(script_with_bad_dep)

    # Path traversal entrypoint
    escape_script = """
api_version: hoploom.plugin/v1
key: local.escape
name: Escape
version: 0.1.0
description: Traversal rejected
tier: python_script
entrypoint: ../outside.py
capabilities:
  - kind: host.service
    operations:
      - id: status
        title: Status
        data_source:
          kind: local_metadata
"""
    with pytest.raises(ValidationError, match="\\.\\."):
        parse_manifest_text(escape_script, root_dir=tmp_path)


def test_directory_sha256_is_deterministic_and_refuses_symlinks(tmp_path):
    plug = tmp_path / "plug"
    plug.mkdir()
    (plug / "plugin.yaml").write_text("a: 1\n", encoding="utf-8")
    (plug / "main.py").write_text("print(1)\n", encoding="utf-8")
    h1 = compute_directory_sha256(plug)
    h2 = compute_directory_sha256(plug)
    assert h1 == h2

    (plug / "main.py").write_text("print(2)\n", encoding="utf-8")
    assert compute_directory_sha256(plug) != h1

    if os.name != "nt":
        outside = tmp_path / "secret.txt"
        outside.write_text("nope", encoding="utf-8")
        (plug / "link.py").symlink_to(outside)
        with pytest.raises(ValidationError, match="symlink"):
            compute_directory_sha256(plug)


def test_plugin_key_and_secret_config_validation():
    assert validate_plugin_key("local.slurm-ops") == "local.slurm-ops"
    with pytest.raises(ValidationError):
        validate_plugin_key("NoNamespace")
    with pytest.raises(ValidationError):
        validate_plugin_key("BAD.Upper")

    assert validate_plugin_config({"partition": "gpu", "limit": 20}) == {"partition": "gpu", "limit": 20}
    for bad_key in ("password", "api_key", "auth_token", "my_secret", "passphrase"):
        with pytest.raises(ValidationError, match="secret"):
            validate_plugin_config({bad_key: "hunter2"})

from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path


APP_NAME = "ssh-server-manager"


def skill_root() -> Path:
    return Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    override = os.environ.get("SSM_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    try:
        from platformdirs import user_data_path

        return Path(user_data_path(APP_NAME, appauthor=False))
    except ImportError:
        home = Path.home()
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / APP_NAME
        if os.name == "nt":
            return Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")) / APP_NAME
        return Path(os.environ.get("XDG_DATA_HOME", home / ".local" / "share")) / APP_NAME


def _writable_directory(path: Path) -> bool:
    try:
        ensure_private_dir(path)
    except OSError:
        return False
    probe = path / ".write-probe"
    try:
        probe.touch()
        probe.unlink()
        return True
    except OSError:
        return False


def ensure_private_dir(path: Path) -> Path:
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise RuntimeError(f"private data path is not a real directory: {path}")
        if os.name != "nt" and info.st_uid != os.getuid():
            raise RuntimeError(f"private data directory is owned by another user: {path}")
    else:
        path.mkdir(parents=True, mode=stat.S_IRWXU)
    if os.name != "nt":
        current_mode = stat.S_IMODE(path.stat().st_mode)
        if current_mode != stat.S_IRWXU:
            path.chmod(stat.S_IRWXU)
    return path


def database_path() -> Path:
    return data_dir() / "manager.db"


def runtime_dir() -> Path:
    override = os.environ.get("SSM_RUNTIME_DIR")
    if override:
        base = Path(override).expanduser()
    elif os.name == "nt":
        base = data_dir() / "runtime"
    else:
        # Keep this path short: OpenSSH limits Unix-domain ControlPath length.
        base = Path("/tmp") / f"ssm-{os.getuid()}"
    return ensure_private_dir(base.resolve())


def error_log_path() -> Path:
    """Private, mode-600 log for unexpected UI server failures (tracebacks only)."""
    return runtime_dir() / "ui-errors.log"


def original_ssh_config_path() -> Path:
    override = os.environ.get("SSM_ORIGINAL_SSH_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".ssh" / "config"


def managed_ssh_config_path() -> Path:
    override = os.environ.get("SSM_MANAGED_SSH_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".ssh" / "ssh-server-manager.conf"


def cache_dir() -> Path:
    """Private per-user cache; the fallback home for a managed config that cannot
    be written next to the user's own SSH files.

    A privacy control can deny the platform cache root too, so the runtime
    directory (already used for the UI record, socket paths and error log) is
    the last resort before the caller reports an unusable location.
    """
    if os.environ.get("SSM_CACHE_DIR"):
        base = Path(os.environ["SSM_CACHE_DIR"]).expanduser()
    else:
        home = Path.home()
        if sys.platform == "darwin":
            base = home / "Library" / "Caches" / APP_NAME
        elif os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")) / APP_NAME / "cache"
        else:
            base = Path(os.environ.get("XDG_CACHE_HOME", home / ".cache")) / APP_NAME
    if not _writable_directory(base):
        return ensure_private_dir(runtime_dir())
    return ensure_private_dir(base.resolve())


def asset_dir() -> Path:
    return Path(__file__).resolve().parent / "assets" / "ui"


def builtin_plugins_dir() -> Path:
    return Path(__file__).resolve().parent / "builtin_plugins"


def official_plugins_dir() -> Path:
    return Path(__file__).resolve().parent / "official_plugins"


def plugins_dir() -> Path:
    override = os.environ.get("SSM_PLUGINS_DIR")
    if override:
        base = Path(override).expanduser().resolve()
    else:
        base = data_dir() / "plugins"
    return ensure_private_dir(base)


def plugin_workspace_dir() -> Path:
    return ensure_private_dir(plugins_dir() / "workspace")


def plugin_drafts_dir() -> Path:
    return ensure_private_dir(plugins_dir() / "drafts")


def plugin_installed_dir() -> Path:
    return ensure_private_dir(plugins_dir() / "installed")


def plugin_envs_dir() -> Path:
    return ensure_private_dir(plugins_dir() / "envs")


def plugin_stage_dir(request_id: str | None = None) -> Path:
    root = ensure_private_dir(runtime_dir() / "plugin-stage")
    if request_id is None:
        return root
    token = str(request_id).strip()
    if not token or "/" in token or "\\" in token or token in {".", ".."}:
        raise ValueError("plugin stage request id must be a single path segment")
    return ensure_private_dir(root / token)


def remove_tree_best_effort(path: Path) -> None:
    """Remove a temporary directory tree, clearing read-only bits on Windows."""
    if not path.exists():
        return

    def _clear_readonly(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_clear_readonly)
        else:
            shutil.rmtree(path, onerror=_clear_readonly)
    except OSError:
        pass

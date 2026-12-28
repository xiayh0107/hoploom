"""Per-user login items. Registration never starts or stops a running job."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys

from .db import ConflictError
from .validation import CONTROL_RE, ValidationError


_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_CONFLICT = "The login item was changed outside Hoploom. Review it in your system startup settings."


def login_backend() -> str | None:
    if sys.platform == "darwin":
        return "launchd"
    if sys.platform == "win32":
        return "windows-run"
    if sys.platform.startswith("linux"):
        return "systemd" if Path("/run/systemd/system").is_dir() else "xdg"
    return None


def _quoted(argument: str, *, desktop: bool) -> str:
    # Both formats expand % codes. Desktop entries unescape the key once
    # before interpreting quoting on the Exec line.
    value = argument.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    if desktop:
        value = value.replace("$", "\\$").replace("`", "\\`").replace("\\", "\\\\")
    return f'"{value}"'


class LoginItem:
    """One fixed name per database, even when multiple installations share it."""

    def __init__(self, backend: str, database: Path):
        self.backend = backend
        key = sha256(os.fsencode(os.path.normcase(database))).hexdigest()[:16]
        self.name = "io.hoploom.heartbeat-" + key
        self.link: Path | None = None
        if backend == "windows-run":
            self.name = "Hoploom Heartbeat " + key
        elif backend == "launchd":
            self.path = Path.home() / "Library" / "LaunchAgents" / (self.name + ".plist")
        else:
            config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
            if not config.is_absolute():
                config = Path.home() / ".config"
            if backend == "systemd":
                self.path = config / "systemd/user" / (self.name + ".service")
                self.link = self.path.parent / "default.target.wants" / self.path.name
            elif backend == "xdg":
                self.path = config / "autostart" / (self.name + ".desktop")
            else:
                raise ValidationError("Heartbeat login startup is unavailable on this system.")

    def render(self, argv: list[str]) -> bytes:
        if any(CONTROL_RE.search(arg) for arg in argv):
            raise ValidationError("The installation or database path contains unsupported characters.")
        if self.backend == "windows-run":
            command = subprocess.list2cmdline(argv)
            if len(command.encode("utf-16-le")) > 520:
                raise ValidationError("Windows startup command exceeds 260 characters. Use a shorter installation path.")
            return command.encode()
        if self.backend == "launchd":
            return plistlib.dumps({"Label": self.name, "ProgramArguments": argv, "RunAtLoad": True})
        args = " ".join(_quoted(arg, desktop=self.backend == "xdg") for arg in argv)
        if self.backend == "xdg":
            return ("[Desktop Entry]\nType=Application\nName=Hoploom Heartbeat\n"
                    f"Terminal=false\nExec={args}\n").encode()
        return ("[Unit]\nDescription=Hoploom Heartbeat\n\n[Service]\nType=simple\n"
                f"ExecStart=:{args}\nRestart=no\n\n[Install]\nWantedBy=default.target\n").encode()

    def read(self) -> bytes | None:
        try:
            if self.backend == "windows-run":
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
                    value, kind = winreg.QueryValueEx(key, self.name)
                if kind != winreg.REG_SZ:
                    raise ConflictError(_CONFLICT)
                return value.encode()
            if self.link and os.path.lexists(self.link):
                if not self.link.is_symlink() or os.readlink(self.link) != "../" + self.path.name:
                    raise ConflictError(_CONFLICT)
            if not stat.S_ISREG(self.path.lstat().st_mode):
                raise ConflictError(_CONFLICT)
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def registered(self) -> bool:
        return self.link is None or self.link.is_symlink()

    def install(self, content: bytes) -> bool:
        """Return whether this call created a new entry."""
        current = self.read()
        if current is not None and current != content:
            raise ConflictError(_CONFLICT)
        if self.backend == "windows-run":
            if current is None:
                import winreg

                with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, content.decode())
            return current is None
        created = False
        try:
            if current is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                created = True
                with os.fdopen(fd, "wb") as handle:
                    handle.write(content)
            if self.link and not self.link.is_symlink():
                self.link.parent.mkdir(parents=True, exist_ok=True)
                self.link.symlink_to("../" + self.path.name)
            return created
        except OSError:
            if created:
                self.path.unlink(missing_ok=True)
            raise

    def remove(self, fingerprint: str) -> None:
        current = self.read()
        if current is not None and sha256(current).hexdigest() != fingerprint:
            raise ConflictError(_CONFLICT)
        if self.backend == "windows-run":
            if current is not None:
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, self.name)
        else:
            if self.link:
                self.link.unlink(missing_ok=True)
            self.path.unlink(missing_ok=True)

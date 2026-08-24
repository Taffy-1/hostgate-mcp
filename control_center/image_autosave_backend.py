from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

from image_autosave.config import BridgeSettings, SettingsStore, TokenStore
from image_autosave.store import AutosaveEvent, AutosaveStore


@dataclass(frozen=True, slots=True)
class ImageAutosaveStatus:
    healthy: bool
    pid: int | None
    endpoint: str
    settings: BridgeSettings
    extension_connected: bool
    extension_last_seen: str | None
    extension_version: str | None
    extension_page_url: str | None
    counts: dict[str, int]
    latest_saved: AutosaveEvent | None


class ImageAutosaveControl:
    def __init__(self, project_root: str | Path) -> None:
        self.project_root = Path(project_root).resolve()
        self.runtime_dir = self.project_root / "data" / "image_autosave"
        self.settings_store = SettingsStore(self.runtime_dir / "settings.json")
        self.token_store = TokenStore(self.runtime_dir / "bridge.token")
        self.database_path = self.runtime_dir / "events.sqlite3"
        self.bridge_script = self.project_root / "image_autosave_bridge.py"
        self.python = self.project_root / ".venv" / "Scripts" / "python.exe"
        self.log_path = self.runtime_dir / "bridge.log"

    def settings(self) -> BridgeSettings:
        settings = self.settings_store.load()
        if not self.settings_store.path.exists():
            self.settings_store.save(settings)
        return settings

    def save_settings(self, settings: BridgeSettings) -> None:
        self.settings_store.save(settings.validate())

    def pairing_token(self) -> str:
        return self.token_store.get_or_create()

    def rotate_pairing_token(self) -> str:
        return self.token_store.rotate()

    def store(self) -> AutosaveStore:
        return AutosaveStore(self.database_path)

    def status(self) -> ImageAutosaveStatus:
        settings = self.settings()
        health = self._health_payload(settings)
        healthy = health is not None
        pid_value = health.get("pid") if health else None
        try:
            pid = int(pid_value) if pid_value is not None else None
        except (TypeError, ValueError):
            pid = None
        store = self.store()
        extension = store.extension_state()
        last_seen = extension.get("last_seen")
        return ImageAutosaveStatus(
            healthy=healthy,
            pid=pid,
            endpoint=f"http://{settings.host}:{settings.port}",
            settings=settings,
            extension_connected=self._recent(last_seen, seconds=45),
            extension_last_seen=last_seen,
            extension_version=extension.get("extension_version"),
            extension_page_url=extension.get("page_url"),
            counts=store.counts(),
            latest_saved=store.latest_saved(),
        )

    def recent_events(self, limit: int = 50) -> tuple[AutosaveEvent, ...]:
        return self.store().recent_events(limit)

    def start(self, timeout_seconds: float = 8.0) -> ImageAutosaveStatus:
        settings = self.settings()
        if self._health(settings):
            return self.status()
        if not self.python.exists():
            raise RuntimeError(f"Python virtual environment not found: {self.python}")
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        log_handle = self.log_path.open("a", encoding="utf-8")
        creationflags = 0
        if sys.platform == "win32":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        subprocess.Popen(
            [str(self.python), str(self.bridge_script)],
            cwd=str(self.project_root),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
            creationflags=creationflags,
            close_fds=True,
        )
        log_handle.close()
        return self._wait_for_health(True, timeout_seconds)

    def stop(self, timeout_seconds: float = 8.0) -> ImageAutosaveStatus:
        settings = self.settings()
        health = self._health_payload(settings)
        if health is not None:
            pid_value = health.get("pid")
            try:
                pid = int(pid_value)
            except (TypeError, ValueError):
                pid = self._legacy_bridge_pid(settings.port)
                if pid is None:
                    raise RuntimeError("Image autosave bridge health response has no valid PID.")
            if pid == os.getpid():
                raise RuntimeError("Refusing to stop the Control Center process.")
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        return self._wait_for_health(False, timeout_seconds)

    def restart(self, timeout_seconds: float = 10.0) -> ImageAutosaveStatus:
        if self.status().healthy:
            self.stop(timeout_seconds=min(5.0, timeout_seconds))
        return self.start(timeout_seconds=timeout_seconds)

    def apply_settings_and_restart(self, settings: BridgeSettings) -> ImageAutosaveStatus:
        self.save_settings(settings)
        return self.restart()

    def _health_payload(self, settings: BridgeSettings) -> dict | None:
        url = f"http://{settings.host}:{settings.port}/health"
        try:
            with urlopen(url, timeout=0.8) as response:  # noqa: S310 - loopback only
                payload = json.loads(response.read().decode("utf-8"))
                if response.status == 200 and isinstance(payload, dict) and payload.get("ok"):
                    return payload
        except Exception:
            pass
        return None

    def _health(self, settings: BridgeSettings) -> bool:
        return self._health_payload(settings) is not None

    def _wait_for_health(self, expected: bool, timeout_seconds: float) -> ImageAutosaveStatus:
        deadline = time.monotonic() + max(0.5, timeout_seconds)
        while time.monotonic() < deadline:
            status = self.status()
            if status.healthy == expected:
                return status
            time.sleep(0.2)
        state = "healthy" if expected else "stopped"
        raise RuntimeError(f"Image autosave bridge did not become {state} in time.")

    def _legacy_bridge_pid(self, port: int) -> int | None:
        script = (
            "$l = Get-NetTCPConnection -LocalPort " + str(int(port)) +
            " -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($null -ne $l) { $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $l.OwningProcess) -ErrorAction SilentlyContinue; "
            "if ($null -ne $p) { [pscustomobject]@{ pid = [int]$l.OwningProcess; command_line = [string]$p.CommandLine } | ConvertTo-Json -Compress } }"
        )
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            return None
        try:
            payload = json.loads(completed.stdout)
            pid = int(payload.get("pid"))
            command = str(payload.get("command_line") or "")
        except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
            return None
        if "image_autosave_bridge.py" not in command:
            return None
        return pid

    @staticmethod
    def _recent(value: str | None, *, seconds: float) -> bool:
        if not value:
            return False
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
            return 0 <= age <= seconds
        except ValueError:
            return False

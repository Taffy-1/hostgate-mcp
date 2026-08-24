from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import secrets
from typing import Any


DEFAULT_OUTPUT_DIR = Path(r"D:\Application\WallerPapper\result")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17891
DEFAULT_MAX_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_PIXELS = 40_000_000
DEFAULT_RATE_LIMIT_PER_MINUTE = 30
DEFAULT_ALLOWED_ORIGINS = (
    "https://chatgpt.com",
    "https://chat.openai.com",
)


@dataclass(frozen=True, slots=True)
class BridgeSettings:
    enabled: bool = True
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    output_dir: str = str(DEFAULT_OUTPUT_DIR)
    max_bytes: int = DEFAULT_MAX_BYTES
    max_pixels: int = DEFAULT_MAX_PIXELS
    rate_limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS

    def validate(self) -> "BridgeSettings":
        if self.host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Image autosave bridge may only bind to loopback.")
        if not (1 <= int(self.port) <= 65535):
            raise ValueError("port must be between 1 and 65535")
        if not (1024 <= int(self.max_bytes) <= 100 * 1024 * 1024):
            raise ValueError("max_bytes must be between 1 KiB and 100 MiB")
        if not (1_000_000 <= int(self.max_pixels) <= 100_000_000):
            raise ValueError("max_pixels must be between 1 MP and 100 MP")
        if not (1 <= int(self.rate_limit_per_minute) <= 600):
            raise ValueError("rate_limit_per_minute must be between 1 and 600")
        output_dir = Path(self.output_dir).expanduser().resolve()
        if output_dir.anchor == str(output_dir):
            raise ValueError("output_dir may not be a filesystem root")
        if not self.allowed_origins:
            raise ValueError("At least one allowed origin is required")
        for origin in self.allowed_origins:
            if not origin.startswith("https://"):
                raise ValueError("allowed origins must use HTTPS")
        return self

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> "BridgeSettings":
        origins = value.get("allowed_origins", DEFAULT_ALLOWED_ORIGINS)
        if isinstance(origins, list):
            origins = tuple(str(item) for item in origins)
        elif not isinstance(origins, tuple):
            origins = DEFAULT_ALLOWED_ORIGINS
        return cls(
            enabled=bool(value.get("enabled", True)),
            host=str(value.get("host", DEFAULT_HOST)),
            port=int(value.get("port", DEFAULT_PORT)),
            output_dir=str(value.get("output_dir", DEFAULT_OUTPUT_DIR)),
            max_bytes=int(value.get("max_bytes", DEFAULT_MAX_BYTES)),
            max_pixels=int(value.get("max_pixels", DEFAULT_MAX_PIXELS)),
            rate_limit_per_minute=int(
                value.get("rate_limit_per_minute", DEFAULT_RATE_LIMIT_PER_MINUTE)
            ),
            allowed_origins=origins,
        ).validate()


class SettingsStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> BridgeSettings:
        if not self.path.exists():
            return BridgeSettings().validate()
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("image autosave settings must be a JSON object")
        return BridgeSettings.from_mapping(payload)

    def save(self, settings: BridgeSettings) -> None:
        settings.validate()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = asdict(settings)
        payload["allowed_origins"] = list(settings.allowed_origins)
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp.replace(self.path)


class TokenStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def get_or_create(self) -> str:
        if self.path.exists():
            token = self.path.read_text(encoding="utf-8").strip()
            if len(token) >= 43:
                return token
        return self.rotate()

    def rotate(self) -> str:
        token = secrets.token_urlsafe(32)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(token + "\n", encoding="utf-8")
        temp.replace(self.path)
        return token

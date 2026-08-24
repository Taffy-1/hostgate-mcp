from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
import time
from typing import Final
from urllib.parse import urlparse
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from . import __version__
from .config import BridgeSettings
from .store import AutosaveStore

TOKEN_HEADER: Final = "X-WallerPapper-Token"
FILE_ID_HEADER: Final = "X-WallerPapper-File-Id"
SOURCE_URL_HEADER: Final = "X-WallerPapper-Source-Url"
EXTENSION_VERSION_HEADER: Final = "X-WallerPapper-Extension-Version"
PAGE_URL_HEADER: Final = "X-WallerPapper-Page-Url"
SUPPORTED_FORMATS: Final = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
    "AVIF": ("image/avif", ".avif"),
}


@dataclass(frozen=True, slots=True)
class ValidatedImage:
    mime_type: str
    extension: str
    width: int
    height: int
    digest: str


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = int(limit)
        self.window_seconds = float(window_seconds)
        self._events: deque[float] = deque()
        self._lock = Lock()

    def allow(self) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            while self._events and self._events[0] < cutoff:
                self._events.popleft()
            if len(self._events) >= self.limit:
                return False
            self._events.append(now)
            return True


class ImageAutosaveHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler_class: type[BaseHTTPRequestHandler],
        *,
        settings: BridgeSettings,
        token: str,
        store: AutosaveStore,
    ) -> None:
        settings.validate()
        self.settings = settings
        self.token = token
        self.store = store
        self.output_dir = Path(settings.output_dir).expanduser().resolve()
        self.rate_limiter = RateLimiter(settings.rate_limit_per_minute)
        super().__init__(server_address, request_handler_class)


class ImageAutosaveHandler(BaseHTTPRequestHandler):
    server: ImageAutosaveHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write(f"[image-autosave] {self.address_string()} - {fmt % args}\n")

    def _origin(self) -> str | None:
        return self.headers.get("Origin")

    def _origin_allowed(self) -> bool:
        origin = self._origin()
        if origin is None:
            return True
        if origin in self.server.settings.allowed_origins:
            return True
        return origin.startswith("chrome-extension://")

    def _cors_origin(self) -> str | None:
        origin = self._origin()
        return origin if origin and self._origin_allowed() else None

    def _authenticated(self) -> bool:
        supplied = self.headers.get(TOKEN_HEADER, "")
        return bool(supplied) and hmac.compare_digest(supplied, self.server.token)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        cors_origin = self._cors_origin()
        if cors_origin:
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _reject(self, status: int, error: str, detail: str | None = None) -> None:
        self.server.store.record_event("rejected", detail=detail or error)
        payload: dict[str, object] = {"ok": False, "error": error}
        if detail:
            payload["detail"] = detail
        self._send_json(status, payload)

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._origin_allowed():
            self._send_json(403, {"ok": False, "error": "origin_not_allowed"})
            return
        self.send_response(204)
        cors_origin = self._cors_origin()
        if cors_origin:
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            ", ".join(
                [
                    "Content-Type",
                    TOKEN_HEADER,
                    FILE_ID_HEADER,
                    SOURCE_URL_HEADER,
                    EXTENSION_VERSION_HEADER,
                    PAGE_URL_HEADER,
                ]
            ),
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not self._origin_allowed():
            self._send_json(403, {"ok": False, "error": "origin_not_allowed"})
            return
        if path == "/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "wallerpapper-chatgpt-image-autosave",
                    "version": __version__,
                    "authentication": "required",
                    "pid": os.getpid(),
                },
            )
            return
        if path == "/status":
            if not self._authenticated():
                self._send_json(401, {"ok": False, "error": "authentication_required"})
                return
            self._send_json(200, self._status_payload())
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not self._origin_allowed():
            self._reject(403, "origin_not_allowed")
            return
        if not self._authenticated():
            self._reject(401, "authentication_required")
            return
        if path == "/heartbeat":
            self.server.store.heartbeat(
                extension_version=self.headers.get(EXTENSION_VERSION_HEADER),
                page_url=self.headers.get(PAGE_URL_HEADER),
            )
            self._send_json(200, {"ok": True})
            return
        if path != "/image":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        if not self.server.settings.enabled:
            self._reject(503, "autosave_disabled")
            return
        if not self.server.rate_limiter.allow():
            self._reject(429, "rate_limited")
            return
        self._handle_image()

    def _handle_image(self) -> None:
        raw_length = self.headers.get("Content-Length")
        try:
            content_length = int(raw_length or "")
        except ValueError:
            content_length = -1
        if content_length <= 0:
            self._reject(411, "content_length_required")
            return
        if content_length > self.server.settings.max_bytes:
            self._reject(413, "image_too_large")
            return

        data = self.rfile.read(content_length)
        if len(data) != content_length:
            self._reject(400, "incomplete_body")
            return

        try:
            image = validate_image(data, max_pixels=self.server.settings.max_pixels)
        except ValueError as exc:
            self._reject(415, "invalid_image", str(exc))
            return

        file_id = sanitize_file_id(self.headers.get(FILE_ID_HEADER)) or None
        filename = build_filename(file_id, image.digest, image.extension)
        target = self.server.output_dir / filename
        self.server.output_dir.mkdir(parents=True, exist_ok=True)

        duplicate = target.exists()
        if duplicate:
            self.server.store.record_event(
                "duplicate",
                file_id=file_id,
                path=str(target),
                size_bytes=len(data),
                width=image.width,
                height=image.height,
                sha256=image.digest,
            )
        else:
            temp = self.server.output_dir / f".{filename}.{uuid4().hex}.tmp"
            try:
                with temp.open("xb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, target)
            except Exception as exc:
                self.server.store.record_event(
                    "error",
                    file_id=file_id,
                    size_bytes=len(data),
                    width=image.width,
                    height=image.height,
                    sha256=image.digest,
                    detail=f"write_failed: {type(exc).__name__}: {exc}",
                )
                self._send_json(500, {"ok": False, "error": "write_failed"})
                return
            finally:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            self.server.store.record_event(
                "saved",
                file_id=file_id,
                path=str(target),
                size_bytes=len(data),
                width=image.width,
                height=image.height,
                sha256=image.digest,
            )

        self._send_json(
            200,
            {
                "ok": True,
                "saved_path": str(target),
                "already_saved": duplicate,
                "size_bytes": len(data),
                "sha256": image.digest,
                "mime_type": image.mime_type,
                "width": image.width,
                "height": image.height,
                "file_id": file_id,
            },
        )

    def _status_payload(self) -> dict[str, object]:
        latest = self.server.store.latest_saved()
        extension = self.server.store.extension_state()
        return {
            "ok": True,
            "service": "wallerpapper-chatgpt-image-autosave",
            "version": __version__,
            "enabled": self.server.settings.enabled,
            "output_dir": str(self.server.output_dir),
            "limits": {
                "max_bytes": self.server.settings.max_bytes,
                "max_pixels": self.server.settings.max_pixels,
                "rate_limit_per_minute": self.server.settings.rate_limit_per_minute,
            },
            "counts": self.server.store.counts(),
            "extension": extension,
            "latest_saved": (
                {
                    "timestamp": latest.timestamp,
                    "path": latest.path,
                    "size_bytes": latest.size_bytes,
                    "width": latest.width,
                    "height": latest.height,
                    "sha256": latest.sha256,
                }
                if latest
                else None
            ),
        }


def sanitize_file_id(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")[:96]


def build_filename(file_id: str | None, digest: str, extension: str) -> str:
    safe = sanitize_file_id(file_id)
    stem = f"chatgpt_{safe}_{digest[:12]}" if safe else f"chatgpt_{digest[:20]}"
    return stem + extension


def validate_image(data: bytes, *, max_pixels: int) -> ValidatedImage:
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            image_format = str(image.format or "").upper()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("Pillow could not decode the supplied bytes") from exc

    if image_format not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported decoded image format: {image_format or 'unknown'}")
    if width <= 0 or height <= 0:
        raise ValueError("Image dimensions must be positive")
    if width * height > max_pixels:
        raise ValueError(f"Image exceeds pixel limit ({width}x{height})")
    mime_type, extension = SUPPORTED_FORMATS[image_format]
    return ValidatedImage(
        mime_type=mime_type,
        extension=extension,
        width=width,
        height=height,
        digest=hashlib.sha256(data).hexdigest(),
    )


def build_server(
    *,
    settings: BridgeSettings,
    token: str,
    store: AutosaveStore,
    bind_port: int | None = None,
) -> ImageAutosaveHTTPServer:
    settings.validate()
    return ImageAutosaveHTTPServer(
        (settings.host, settings.port if bind_port is None else bind_port),
        ImageAutosaveHandler,
        settings=settings,
        token=token,
        store=store,
    )

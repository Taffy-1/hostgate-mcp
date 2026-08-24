from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Final
from urllib.parse import urlparse
from uuid import uuid4

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 17891
DEFAULT_OUTPUT_DIR: Final = Path(r"D:\Application\WallerPapper\result")
DEFAULT_MAX_BYTES: Final = 25 * 1024 * 1024
ALLOWED_ORIGINS: Final = frozenset(
    {
        "https://chatgpt.com",
        "https://chat.openai.com",
    }
)


@dataclass(frozen=True)
class ImageType:
    mime: str
    extension: str


def detect_image_type(data: bytes) -> ImageType | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ImageType("image/png", ".png")
    if data.startswith(b"\xff\xd8\xff"):
        return ImageType("image/jpeg", ".jpg")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ImageType("image/webp", ".webp")
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ImageType("image/gif", ".gif")
    if len(data) >= 16 and data[4:8] == b"ftyp" and data[8:12] in {b"avif", b"avis"}:
        return ImageType("image/avif", ".avif")
    return None


def sanitize_file_id(value: str | None) -> str:
    if not value:
        return ""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    return cleaned[:96]


def build_filename(file_id: str | None, digest: str, image_type: ImageType) -> str:
    safe_id = sanitize_file_id(file_id)
    if safe_id:
        stem = f"chatgpt_{safe_id}_{digest[:12]}"
    else:
        stem = f"chatgpt_{digest[:20]}"
    return f"{stem}{image_type.extension}"


class ImageAutosaveHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler_class: type[BaseHTTPRequestHandler],
        *,
        output_dir: Path,
        max_bytes: int,
        allowed_origins: frozenset[str],
    ) -> None:
        self.output_dir = output_dir
        self.max_bytes = max_bytes
        self.allowed_origins = allowed_origins
        super().__init__(server_address, request_handler_class)


class ImageAutosaveHandler(BaseHTTPRequestHandler):
    server: ImageAutosaveHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write(
            f"[image-autosave] {self.address_string()} - {fmt % args}\n"
        )

    def _origin(self) -> str | None:
        return self.headers.get("Origin")

    def _origin_allowed(self) -> bool:
        origin = self._origin()
        return origin is None or origin in self.server.allowed_origins

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        origin = self._origin()
        if origin in self.server.allowed_origins:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib HTTP API
        if urlparse(self.path).path != "/image":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._origin_allowed():
            self._send_json(403, {"ok": False, "error": "origin_not_allowed"})
            return

        self.send_response(204)
        origin = self._origin()
        if origin in self.server.allowed_origins:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, X-WallerPapper-File-Id, X-WallerPapper-Source-Url",
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - stdlib HTTP API
        if urlparse(self.path).path != "/health":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._origin_allowed():
            self._send_json(403, {"ok": False, "error": "origin_not_allowed"})
            return
        self._send_json(
            200,
            {
                "ok": True,
                "service": "wallerpapper-chatgpt-image-autosave",
                "output_dir": str(self.server.output_dir),
                "max_bytes": self.server.max_bytes,
            },
        )

    def do_POST(self) -> None:  # noqa: N802 - stdlib HTTP API
        if urlparse(self.path).path != "/image":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._origin_allowed():
            self._send_json(403, {"ok": False, "error": "origin_not_allowed"})
            return

        raw_length = self.headers.get("Content-Length")
        try:
            content_length = int(raw_length or "")
        except ValueError:
            content_length = -1

        if content_length <= 0:
            self._send_json(411, {"ok": False, "error": "content_length_required"})
            return
        if content_length > self.server.max_bytes:
            self._send_json(
                413,
                {
                    "ok": False,
                    "error": "image_too_large",
                    "max_bytes": self.server.max_bytes,
                },
            )
            return

        data = self.rfile.read(content_length)
        if len(data) != content_length:
            self._send_json(400, {"ok": False, "error": "incomplete_body"})
            return

        image_type = detect_image_type(data)
        if image_type is None:
            self._send_json(415, {"ok": False, "error": "unsupported_image"})
            return

        digest = hashlib.sha256(data).hexdigest()
        file_id = self.headers.get("X-WallerPapper-File-Id")
        filename = build_filename(file_id, digest, image_type)
        target = self.server.output_dir / filename

        self.server.output_dir.mkdir(parents=True, exist_ok=True)

        already_saved = target.exists()
        if not already_saved:
            temp = self.server.output_dir / f".{filename}.{uuid4().hex}.tmp"
            try:
                with temp.open("xb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, target)
            finally:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

        self._send_json(
            200,
            {
                "ok": True,
                "saved_path": str(target),
                "bytes_written": 0 if already_saved else len(data),
                "size_bytes": len(data),
                "sha256": digest,
                "mime_type": image_type.mime,
                "file_id": sanitize_file_id(file_id) or None,
                "already_saved": already_saved,
            },
        )


def build_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    max_bytes: int = DEFAULT_MAX_BYTES,
    allowed_origins: frozenset[str] = ALLOWED_ORIGINS,
) -> ImageAutosaveHTTPServer:
    output_dir = Path(output_dir).expanduser().resolve()
    return ImageAutosaveHTTPServer(
        (host, port),
        ImageAutosaveHandler,
        output_dir=output_dir,
        max_bytes=max_bytes,
        allowed_origins=allowed_origins,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Save ChatGPT-generated images posted by the WallerPapper Chrome extension."
    )
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    server = build_server(
        host=args.host,
        port=args.port,
        output_dir=args.output_dir,
        max_bytes=args.max_bytes,
    )
    host, port = server.server_address[:2]
    print(
        json.dumps(
            {
                "ok": True,
                "service": "wallerpapper-chatgpt-image-autosave",
                "listen": f"http://{host}:{port}",
                "output_dir": str(server.output_dir),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

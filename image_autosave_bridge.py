from __future__ import annotations

import argparse
import json
from pathlib import Path

from image_autosave.config import SettingsStore, TokenStore
from image_autosave.server import build_server
from image_autosave.store import AutosaveStore


RUNTIME_DIR = Path(__file__).resolve().parent / "data" / "image_autosave"
SETTINGS_PATH = RUNTIME_DIR / "settings.json"
TOKEN_PATH = RUNTIME_DIR / "bridge.token"
DATABASE_PATH = RUNTIME_DIR / "events.sqlite3"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Secure ChatGPT generated-image autosave bridge."
    )
    parser.add_argument("--settings", type=Path, default=SETTINGS_PATH)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings_store = SettingsStore(args.settings)
    settings = settings_store.load()
    if not args.settings.exists():
        settings_store.save(settings)

    token = TokenStore(TOKEN_PATH).get_or_create()
    store = AutosaveStore(DATABASE_PATH)
    server = build_server(settings=settings, token=token, store=store)
    host, port = server.server_address[:2]
    print(
        json.dumps(
            {
                "ok": True,
                "service": "wallerpapper-chatgpt-image-autosave",
                "listen": f"http://{host}:{port}",
                "output_dir": str(server.output_dir),
                "token_path": str(TOKEN_PATH),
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

# ChatGPT Image Autosave MVP

This MVP removes local image persistence from the ChatGPT assistant turn lifecycle.

## Goal

When a new ChatGPT-generated image appears in the browser, save the original image bytes automatically to:

`D:\Application\WallerPapper\result`

The assistant does not need to perform a second MCP tool call after image generation.

## Components

### Browser extension

Location: `browser_extension/wallerpapper_autosave/`

The content script runs on ChatGPT and watches for generated image elements matching either:

- `img[src*="/backend-api/estuary/content"]`
- `img[alt^="Generated image"]`

Images already present when the extension starts are marked as seen. Only images that appear afterwards are persisted, which avoids unexpectedly downloading an entire conversation history.

For each new image the extension:

1. waits until the image has loaded;
2. fetches the image URL with the logged-in ChatGPT browser session;
3. verifies the browser response is an image;
4. POSTs the original bytes to `http://127.0.0.1:17891/image`;
5. records the image as saved only after the local bridge reports success.

The file ID is extracted from the estuary URL when available and sent in `X-WallerPapper-File-Id`.

## Local bridge

Run:

```powershell
cd D:\MCP
.\.venv\Scripts\python.exe image_autosave_bridge.py
```

Default listener:

`http://127.0.0.1:17891`

Endpoints:

- `GET /health`
- `POST /image`

The bridge is intentionally loopback-only by default and accepts browser-origin requests only from ChatGPT origins. It validates the image using magic bytes rather than trusting the declared `Content-Type`.

Supported MVP formats:

- PNG
- JPEG
- WebP
- GIF
- AVIF

Files are named from the ChatGPT file ID when available plus a SHA-256 prefix. Reposting the same image/file ID resolves to the same target and returns `already_saved=true` instead of creating duplicate files.

Writes use a temporary file followed by `os.replace` into the result directory.

## Chrome installation

1. Open `chrome://extensions`.
2. Enable Developer mode.
3. Choose **Load unpacked**.
4. Select `D:\MCP\browser_extension\wallerpapper_autosave`.
5. Start `image_autosave_bridge.py`.
6. Reload the ChatGPT tab once so the content script is active.
7. Generate a new image in ChatGPT.
8. Verify a new image appears under `D:\Application\WallerPapper\result`.

The browser console will log either:

`[WallerPapper Autosave] saved ...`

or a failure message if the bridge is not reachable.

## Verification

Automated tests are in `tests/test_image_autosave_bridge.py` and cover:

- health endpoint;
- exact-byte persistence;
- idempotent duplicate handling;
- CORS for ChatGPT;
- rejection of untrusted web origins;
- rejection of non-image payloads.

The remaining end-to-end check requires a real Chrome/ChatGPT session because the generated estuary URL is authenticated by the browser session.

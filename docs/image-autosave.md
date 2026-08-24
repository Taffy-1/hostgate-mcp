# ChatGPT Image Autosave

## Scope

This subsystem turns the proven browser autosave MVP into a bounded local transport for ChatGPT-generated images. WallerPapper remains a passive consumer: it watches its `result` directory and refreshes when files change. The MCP project owns browser detection, localhost transport, authentication, validation, audit state and operational visibility.

## Architecture

```text
ChatGPT Web
  generated <img>
      |
      v
content.js
  - observes DOM
  - fetches the authenticated same-origin image
  - never receives the local pairing token
      |
      v
background.js (extension service worker)
  - stores pairing token in chrome.storage.local
  - posts image bytes to localhost
  - sends heartbeat
  - records last connection/save result for popup
      |
      v
127.0.0.1:17891
image_autosave bridge
  - loopback-only bind
  - token authentication
  - origin validation
  - file-size limit
  - Pillow decode verification
  - decoded pixel limit
  - format allowlist
  - rate limit
  - SHA-256 dedupe
  - atomic temp-write + replace
  - SQLite event/heartbeat state
      |
      v
D:\Application\WallerPapper\result
```

## Security boundary

The browser cannot choose an arbitrary local destination. `/image` accepts only image bytes and metadata; the output directory is local bridge configuration. The bridge refuses non-loopback bind addresses, rejects requests without the pairing token, rejects normal web origins outside the explicit ChatGPT allowlist, and accepts extension-origin requests only when the pairing token is valid.

The content script does not contain the pairing token and never calls localhost directly. The token exists only in the extension service worker's `chrome.storage.local` state and the local runtime file `data/image_autosave/bridge.token`.

Runtime state is excluded from Git:

- `data/image_autosave/settings.json`
- `data/image_autosave/bridge.token`
- `data/image_autosave/events.sqlite3`
- `data/image_autosave/bridge.log`

## HTTP surface

### `GET /health`

Public loopback liveness check. It intentionally does not reveal the output directory or token-protected runtime state.

### `GET /status`

Requires `X-WallerPapper-Token`. Returns bridge version, enabled state, output directory, configured limits, event counts, extension heartbeat metadata and the latest saved image.

### `POST /heartbeat`

Requires `X-WallerPapper-Token`. The extension sends a heartbeat approximately every 20 seconds while a ChatGPT page with the content script is open.

### `POST /image`

Requires `X-WallerPapper-Token`. The request body is the original image bytes. Supported decoded formats are PNG, JPEG, WebP, GIF and AVIF when Pillow can decode them. The bridge validates the decoded format and dimensions rather than trusting the HTTP `Content-Type` header.

## Control Center

The Control Center adds an **Image Autosave / 图片自动保存** page with:

- bridge running/stopped state and PID;
- extension connected/not-connected state from heartbeat freshness;
- endpoint and extension version;
- saved / duplicate / rejected / error counters;
- latest saved image path and dimensions;
- enable/disable switch;
- output directory;
- maximum file size;
- maximum decoded pixels;
- requests-per-minute limit;
- pairing-token reveal/copy/rotation;
- start, stop, restart and apply+restart controls;
- recent autosave event table.

Token rotation immediately invalidates the token stored by the Chrome extension. Copy the new token into the popup after rotation.

## Chrome extension

Load this unpacked directory in `chrome://extensions`:

```text
D:\MCP\browser_extension\wallerpapper_autosave
```

The extension is Manifest V3 and has three logical pieces:

- `content.js`: DOM detection and authenticated ChatGPT image retrieval;
- `background.js`: local transport, pairing token, heartbeat and status cache;
- `popup.html/js/css`: autosave toggle, pairing token entry and connection/save diagnostics.

After updating extension source, click **Reload** for the extension in `chrome://extensions`, then refresh the ChatGPT tab.

## First-time setup

1. Open the MCP Control Center and select **图片自动保存**.
2. Start the image autosave bridge.
3. Copy the pairing token.
4. Load or reload the unpacked Chrome extension.
5. Open the extension popup, paste the token, keep autosave enabled, and click **保存并测试**.
6. Refresh the ChatGPT page.
7. Confirm the Control Center changes the extension state to **已连接**.
8. Generate a new image in ChatGPT. Images already present when the content script starts are intentionally ignored to avoid bulk-saving conversation history.

## Standalone bridge start

The existing helper still works:

```powershell
D:\MCP\scripts\start_image_autosave_bridge.ps1
```

The Control Center is preferred because it exposes state, settings and token management.

## Validation and failure behavior

The bridge records four event kinds in SQLite:

- `saved`: valid new image persisted;
- `duplicate`: the deterministic file path already exists;
- `rejected`: authentication, origin, rate, size or image-validation rejection;
- `error`: server-side persistence failure.

A rejected request never selects a caller-supplied path. Existing image files are never overwritten.

## Tests

Focused coverage:

```powershell
python -m pytest tests/test_image_autosave_bridge.py tests/test_image_autosave_extension.py -q
```

Control Center and i18n regression coverage should also be run:

```powershell
python -m pytest tests/test_control_center_backend.py tests/test_i18n_runtime.py -q
python -m control_center.app --project-root D:\MCP --smoke-test
```

JavaScript syntax checks:

```powershell
node --check browser_extension\wallerpapper_autosave\content.js
node --check browser_extension\wallerpapper_autosave\background.js
node --check browser_extension\wallerpapper_autosave\popup.js
```

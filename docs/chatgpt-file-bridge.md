# ChatGPT File Bridge

## Purpose

`save_chatgpt_file` bridges a file already owned by the ChatGPT host into an allowed local Windows write root without Base64 and without an OpenAI API key. The primary target is generated-image workflows such as an AI wallpaper manager.

## Protocol

The tool declares the top-level `source_file` argument as an OpenAI file parameter:

```python
@mcp.tool(meta={"openai/fileParams": ["source_file"]})
```

When ChatGPT supplies a conversation/generated file to this argument, the host rewrites it to a file-reference object containing a short-lived HTTPS `download_url` plus metadata such as `file_id`, `mime_type`, and `file_name`. The MCP server downloads the bytes during the same tool call and writes them through `FileOperationService.save_external_file`.

The bridge intentionally does not reconstruct an image from model vision and does not send image bytes through model text context. It transfers the original file bytes.

## Security and integrity

- `target` must pass the existing write-root/deny policy.
- Existing targets are rejected; no overwrite occurs.
- The target parent directory must already exist.
- `download_url` must use HTTPS.
- Default maximum download size is 25 MiB; callers may request up to 100 MiB.
- Successful writes return `bytes_written` and `sha256_after` and are recorded by the existing mutation audit layer.
- The current implementation uses exclusive file creation (`xb`). It is overwrite-safe but should not be described as crash-atomic.

## Runtime reload boundary

Python source and MCP tool schema are loaded by the running MCP service. Editing `tools/file_ops.py` does not make a new tool appear in an already-running ChatGPT connector session. A controlled MCP service restart is required before ChatGPT can discover `save_chatgpt_file`.

Do not restart the MCP service from a request that is itself relying on that same MCP connection to finish source review, verification, or Git persistence. Finish and persist the change first, then restart through the normal Control Center / Scheduled Task path.

## End-to-end verification after restart

1. Restart Local File MCP so the updated tool schema is loaded.
2. Confirm ChatGPT tool discovery includes `save_chatgpt_file` and its `source_file` file parameter.
3. Generate a fresh PNG in ChatGPT.
4. Invoke `save_chatgpt_file` with that generated image as `source_file` and a new target such as `D:\\Application\\WallerPapper\\chatgpt_bridge_test.png`.
5. Confirm the result reports `ok=true`, a non-zero `bytes_written`, and a 64-character `sha256_after`.
6. Call `image_info` on the local target and confirm it is a valid PNG with the expected dimensions.
7. If the ChatGPT-side original digest is available, compare SHA-256 values directly. Otherwise the bridge design still preserves bytes by downloading the host-provided file URL and writing those bytes unchanged; the service-level exact-byte test covers this property.

## Test coverage

`tests/test_chatgpt_file_bridge.py` verifies:

- exact input bytes are written unchanged and hashed;
- an existing target is not overwritten;
- write-root policy is enforced.

The first implementation validation passed the configured `agent-targeted` profile with 29 tests passing.

## Initial live-session finding

Before the bridge existed, passing a ChatGPT `/mnt/data/...png` path to the ordinary `copy_file(source: str, target: str)` tool produced the host error `File arg rewrite paths are required when proxied mounts are present`. After synchronizing the new source code, the active connector still did not discover `save_chatgpt_file`, confirming that a controlled service restart is the remaining runtime boundary for the first true ChatGPT-generated-PNG-to-Windows test.

## File parameter schema compatibility note

A live ChatGPT-generated image test on 2026-08-23 exposed an important host-side requirement: the parameter listed in `_meta["openai/fileParams"]` must be exported with an unconstrained/`any` input schema so ChatGPT can replace an internal `/mnt/data/...` artifact path with the authorized file-reference object. Using a constrained annotation such as `dict[str, Any]` caused the installed plugin surface to present the parameter incompatibly and the host rejected generated-image references with `UNREGISTERED_FILE_REFERENCE` before the MCP tool ran.

The bridge therefore uses `source_file: Any` at the tool-schema boundary and retains strict runtime validation after host rewriting (`source_file` must be a dict with an HTTPS `download_url`). This keeps the host integration permissive while preserving the local security boundary.

## Artifact widget probe

`tools/widget_probe.py` adds a diagnostic-only ChatGPT widget at `ui://widget/artifact-file-probe.html`. It does not implement wallpaper behavior. Its purpose is to determine whether an `image_gen` artifact file ID can be resolved by Apps SDK `window.openai.getFileDownloadUrl()`.

Call `artifact_file_probe` with a plain text token such as `probe:file_...`; the `probe:` prefix prevents the ChatGPT host from treating the tool argument itself as a proxied file reference before the widget is rendered. The widget strips the prefix client-side.

The current probe is intentionally self-diagnosing. Its visible table reports these stages independently of MCP callback success: script execution, `window.openai` availability, `toolInput`, token decoding, `getFileDownloadUrl`, download URL resolution, HTTP fetch, and `callTool`. It listens for `openai:set_globals` and retries host-global/tool-input readiness for roughly six seconds. `record_artifact_probe` remains an optional app-only callback; `get_artifact_probe_result` is useful when that callback succeeds, but `status=not_run` no longer makes the experiment opaque because the widget itself displays the failure stage.

Focused coverage lives in `tests/test_widget_probe.py`, which asserts the `text/html+skybridge` resource, output-template/widget metadata, staged diagnostic HTML, and that `artifact_id` remains a normal string rather than an `openai/fileParams` input.

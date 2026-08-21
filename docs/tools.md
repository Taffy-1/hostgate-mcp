# Tool Reference

HostGate MCP registers a core tool set by default and adds format-specific reader families when their optional dependencies are installed.

## Core tools — 20

### Filesystem / text / search — 7

- `list_roots`
- `list_directory`
- `file_info`
- `read_file`
- `search_files`
- `search_text`
- `read_csv`

All reads pass through `PermissionManager`. Large results are bounded by line/row/result limits.

### Mutation tools — 12

- `inspect_file_revision`
- `preview_replace_text`
- `replace_text`
- `create_text_file`
- `append_text_file`
- `create_directory`
- `copy_file`
- `move_file`
- `trash_file`
- `delete_file`
- `mutation_history`
- `restore_file_revision`

Important mutation rules:

- modifications require the appropriate read/write authorization;
- deny paths take precedence;
- exact-file changes use SHA256 revision checks;
- `preview_replace_text` can validate an exact replacement before commit;
- create/copy/move operations do not silently overwrite existing targets;
- `delete_file` requires the expected SHA256;
- mutation attempts and outcomes are audited.

### Direct execution — 1

`exec_command(command, cwd, timeout=30, max_output_chars=100000)` launches one explicitly trusted top-level executable directly.

Key boundaries:

- executable allowlist: `config/execution.toml`;
- configured executables resolve to fixed trusted paths when the service starts;
- `cmd.exe`, Windows PowerShell, and `pwsh` are rejected as top-level trusted executables;
- `cwd` must be allowed for both read and write;
- no shell interpretation of `&`, `|`, `;`, redirects, or similar metacharacters;
- stdin is disabled;
- stdout/stderr retention is bounded;
- timeout and normal completion clean remaining processes attached to the Windows Job Object;
- every attempt/success/failure/timeout/permission rejection is audited.

HostGate is not an OS process sandbox. An authorized executable and its descendants run with the OS privileges of the HostGate service account.

## Optional reader families — up to 9 additional tools

### Excel extra — 2

Install:

```powershell
uv sync --extra excel
```

Tools:

- `inspect_excel`
- `read_excel`

`read_csv` is part of the core installation and does not require this extra.

### PDF extra — 3

Install:

```powershell
uv sync --extra pdf
```

Tools:

- `inspect_pdf`
- `search_pdf_text`
- `read_pdf_page`

### Image extra — 2

Install:

```powershell
uv sync --extra image
```

Tools:

- `image_info`
- `read_image`

### PyTorch extra — 2

Install:

```powershell
uv sync --extra pytorch
```

Tools:

- `inspect_pytorch_checkpoint`
- `inspect_tensor`

Checkpoint inspection uses `weights_only=True`, performs an unsafe-global scan, and prefers metadata/lazy access patterns rather than eagerly materializing arbitrary tensor storage.

## Full tool set — 29

Install all optional families:

```powershell
uv sync --extra all
```

With every extra available, HostGate registers the original full 29-tool set.

Tool availability is dependency-driven: if an optional package is not installed, its corresponding reader family is not registered, while the rest of the MCP server remains available.

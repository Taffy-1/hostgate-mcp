# Security Policy

HostGate MCP exposes local filesystem and process capabilities to MCP clients. Treat configuration and deployment as security-sensitive.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability that could expose credentials, bypass authorization, escape a configured policy boundary, or execute unintended local processes.

For the future public GitHub repository, use a **private GitHub Security Advisory**. A dedicated security contact may be added later.

Please include:

- affected version/commit;
- reproduction steps;
- expected vs actual behavior;
- whether the issue requires an authenticated MCP client;
- relevant Windows/Python versions;
- a minimal proof of concept that avoids destructive actions.

## Security boundaries

### Filesystem policy

Read/write/deny roots constrain HostGate's own filesystem tools. Deny rules take precedence. The `config/`, `data/auth/`, and `data/control_center/` control-plane locations are protected automatically.

### Process execution

`exec_command` launches one trusted **top-level executable** directly with `shell=False` semantics. `cmd.exe`, Windows PowerShell, and `pwsh` are rejected by the execution policy.

Configured executables are resolved to trusted paths when the service starts. Standard input is disabled; retained stdout/stderr are bounded; process lifetime is bounded.

On Windows, the child is created suspended, assigned to a Job Object, and only then resumed. Timeout and normal completion clean up remaining descendants attached to that job.

### What this does NOT guarantee

HostGate is not an OS sandbox.

An authorized executable and its descendants run with the OS privileges of the account running the MCP service. They may access resources outside configured filesystem roots if the OS account itself can access them.

The top-level executable allowlist does not constrain what an already-authorized program can do internally or what descendants it can spawn.

Filesystem permission roots authorize the `cwd` accepted by `exec_command`; they do not interpose on every filesystem operation performed by the launched program.

## Deployment guidance

- Start with the public fail-closed configuration and grant only necessary roots/programs.
- Prefer a dedicated, least-privilege Windows service account for deployments that expose remote MCP access.
- Do not commit `config/secrets.toml`, OAuth databases, audit logs, revision stores, build output, or user-specific permission files.
- Review the Control Center diff before applying policy changes.
- Treat Python, interpreters, package managers, compilers, and scripting runtimes as high-power executables even when they are explicitly allowlisted.
- Do not expose the HTTP service publicly before configuring authentication and verifying the issuer/resource URLs.

See [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) for the detailed assumptions.

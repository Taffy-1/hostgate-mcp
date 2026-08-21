# Contributing to HostGate MCP

Contributions are welcome, but HostGate intentionally favors a small, auditable capability surface over feature count.

## Contribution principles

1. **Solve a demonstrated problem.** New tools or workflows should have a concrete operational or security use case.
2. **Preserve fail-closed behavior.** Configuration errors must not silently widen filesystem or execution authority.
3. **Keep the security boundary explicit.** Do not describe HostGate as an OS sandbox.
4. **Prefer policy/control-plane improvements over unrestricted capability expansion.**
5. **Add regression tests for security-sensitive changes.** Permission resolution, path handling, process execution, OAuth, audit, rollback, and supervisor lifecycle changes require focused tests.
6. **Do not commit local state.** Never include `config/secrets.toml`, OAuth databases, audit logs, revision stores, personal filesystem roots, build output, or machine-specific credentials.

## Development environment

```powershell
uv sync --all-extras
.venv\Scripts\python.exe -m pytest -q
```

Before opening a pull request:

```powershell
.venv\Scripts\python.exe -m compileall -q core tools control_center auth
.venv\Scripts\python.exe -m pytest -q
```

## Pull requests

Please include:

- the problem being solved;
- the security/permission impact, if any;
- tests added or updated;
- user-visible behavior changes;
- documentation updates when configuration or security semantics change.

For vulnerabilities, follow [`SECURITY.md`](SECURITY.md) instead of opening a public issue.

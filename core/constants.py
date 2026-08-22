from pathlib import Path


DEFAULT_EXCLUDED_DIRS = {
    ".git",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
}


PROJECT_ROOT = (
    Path(__file__)
    .resolve()
    .parents[1]
)

CONFIG_DIR = (
    PROJECT_ROOT
    / "config"
)

AUTH_DATA_DIR = (
    PROJECT_ROOT
    / "data"
    / "auth"
)

CONTROL_CENTER_DATA_DIR = (
    PROJECT_ROOT
    / "data"
    / "control_center"
)

CONTROL_CENTER_REVISION_DIR = (
    CONTROL_CENTER_DATA_DIR
    / "revisions"
)

AGENT_RUNTIME_DATA_DIR = (
    PROJECT_ROOT
    / "data"
    / "agent_runtime"
)

AUDIT_DATA_DIR = (
    AUTH_DATA_DIR
    / "audit"
)

MUTATION_AUDIT_LOG = (
    AUDIT_DATA_DIR
    / "mutations.jsonl"
)

OAUTH_DATABASE = (
    AUTH_DATA_DIR
    / "oauth.db"
)

DEFAULT_PERMISSION_CONFIG = (
    PROJECT_ROOT
    / "config"
    / "permissions.toml"
)

DEFAULT_EXECUTION_CONFIG = (
    CONFIG_DIR
    / "execution.toml"
)

DEFAULT_AGENT_RUNTIME_CONFIG = (
    CONFIG_DIR
    / "agent_runtime.toml"
)

DEFAULT_VERIFICATION_CONFIG = (
    CONFIG_DIR
    / "verification.toml"
)

DEFAULT_SECRET_CONFIG = (
    CONFIG_DIR
    / "secrets.toml"
)

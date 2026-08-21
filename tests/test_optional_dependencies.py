from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys


def test_server_imports_without_optional_format_dependencies():
    project_root = Path(__file__).resolve().parents[1]
    script = '''
import importlib.abc
import importlib.util
import sys

blocked_roots = {"openpyxl", "pypdf", "PIL", "torch"}
real_find_spec = importlib.util.find_spec

def fake_find_spec(name, package=None):
    root = name.split(".", 1)[0]
    if root in blocked_roots:
        return None
    return real_find_spec(name, package)

class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in blocked_roots:
            raise ModuleNotFoundError(fullname)
        return None

importlib.util.find_spec = fake_find_spec
sys.meta_path.insert(0, Blocker())
import server
assert server.mcp is not None
print("MINIMAL_IMPORT_OK")
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=project_root,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert "MINIMAL_IMPORT_OK" in result.stdout


def test_tabular_registration_skips_excel_when_openpyxl_is_unavailable(monkeypatch):
    from tools import tabular

    class DummyMCP:
        def __init__(self):
            self.names = []

        def tool(self, **_kwargs):
            def decorator(function):
                self.names.append(function.__name__)
                return function
            return decorator

    monkeypatch.setattr(tabular, "OPENPYXL_AVAILABLE", False)
    mcp = DummyMCP()
    tabular.register_tabular_tools(mcp, object())
    assert mcp.names == ["read_csv"]

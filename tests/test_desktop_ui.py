from __future__ import annotations

from dataclasses import dataclass, field

from core.annotations import DESKTOP_INPUT, READ_ONLY
from core.desktop_ui import DesktopUIService
from tools.desktop_ui import register_desktop_ui_tools


@dataclass
class Node:
    name: str
    control_type: str
    automation_id: str = ""
    children: list["Node"] = field(default_factory=list)


class FakeAudit:
    def __init__(self) -> None:
        self.events = []

    def new_event_id(self) -> str:
        return f"event-{len(self.events) + 1}"

    def record_attempt(self, **kwargs):
        self.events.append(("attempt", kwargs))

    def record_success(self, **kwargs):
        self.events.append(("success", kwargs))

    def record_failure(self, **kwargs):
        self.events.append(("failure", kwargs))


class FakeBackend:
    def __init__(self) -> None:
        self.root_node = Node(
            "Demo",
            "Window",
            "root",
            [
                Node("Search", "Edit", "search-box"),
                Node("Open", "Button", "open-primary"),
                Node("Open", "Button", "open-secondary"),
                Node(
                    "Group",
                    "Pane",
                    "group",
                    [Node("Nested", "Button", "nested")],
                ),
            ],
        )
        self.invoked = []
        self.values = []

    def root(self, hwnd):
        assert hwnd == 42
        return self.root_node

    def children(self, node):
        return list(node.children)

    def properties(self, node):
        return {
            "name": node.name,
            "control_type": node.control_type,
            "automation_id": node.automation_id,
            "class_name": "",
            "enabled": True,
            "visible": True,
            "rectangle": None,
        }

    def invoke(self, node):
        self.invoked.append(node.automation_id)

    def set_value(self, node, value):
        self.values.append((node.automation_id, value))


class FakeMCP:
    def __init__(self) -> None:
        self.tools = {}
        self.annotations = {}

    def tool(self, *, annotations=None):
        def register(func):
            self.tools[func.__name__] = func
            self.annotations[func.__name__] = annotations
            return func
        return register


class FakeToolService:
    def tree(self, **kwargs):
        return {"ok": True, "kind": "tree", "args": kwargs}

    def find_controls(self, **kwargs):
        return {"ok": True, "kind": "find", "args": kwargs}

    def invoke_control(self, **kwargs):
        return {"ok": True, "kind": "invoke", "args": kwargs}

    def set_value(self, **kwargs):
        return {"ok": True, "kind": "set", "args": kwargs}


def test_tree_is_bounded_by_max_nodes() -> None:
    service = DesktopUIService(audit=FakeAudit(), backend=FakeBackend())

    result = service.tree(hwnd=42, max_depth=5, max_nodes=3)

    assert result["node_count"] == 3
    assert result["truncated"] is True
    assert len(result["tree"]["children"]) == 2


def test_find_controls_uses_stable_selector_and_result_limit() -> None:
    service = DesktopUIService(audit=FakeAudit(), backend=FakeBackend())

    result = service.find_controls(
        hwnd=42,
        name="open",
        control_type="button",
        max_results=1,
    )

    assert result["count"] == 1
    assert result["truncated"] is True
    assert result["controls"][0]["automation_id"] == "open-primary"
    assert result["controls"][0]["path"] == "0.1"


def test_invoke_rejects_ambiguous_selector_and_audits_failure() -> None:
    audit = FakeAudit()
    backend = FakeBackend()
    service = DesktopUIService(audit=audit, backend=backend)

    result = service.invoke_control(
        hwnd=42,
        name="Open",
        control_type="Button",
        match="exact",
    )

    assert result["ok"] is False
    assert result["error_code"] == "ValueError"
    assert "ambiguous" in result["error"].lower()
    assert backend.invoked == []
    assert [phase for phase, _ in audit.events] == ["attempt", "failure"]


def test_invoke_unique_control_and_set_value_are_audited() -> None:
    audit = FakeAudit()
    backend = FakeBackend()
    service = DesktopUIService(audit=audit, backend=backend)

    invoked = service.invoke_control(
        hwnd=42,
        automation_id="nested",
    )
    changed = service.set_value(
        hwnd=42,
        automation_id="search-box",
        value="hello UIA",
    )

    assert invoked["ok"] is True
    assert backend.invoked == ["nested"]
    assert changed["ok"] is True
    assert backend.values == [("search-box", "hello UIA")]
    assert [phase for phase, _ in audit.events] == [
        "attempt",
        "success",
        "attempt",
        "success",
    ]
    for _phase, payload in audit.events:
        assert "hello UIA" not in str(payload)


def test_ui_tools_annotations_and_forwarding() -> None:
    mcp = FakeMCP()
    service = FakeToolService()

    returned = register_desktop_ui_tools(mcp, service=service)

    assert returned is service
    assert set(mcp.tools) == {
        "desktop_ui_tree",
        "desktop_find_controls",
        "desktop_invoke_control",
        "desktop_set_value",
    }
    assert mcp.annotations["desktop_ui_tree"] is READ_ONLY
    assert mcp.annotations["desktop_find_controls"] is READ_ONLY
    assert mcp.annotations["desktop_invoke_control"] is DESKTOP_INPUT
    assert mcp.annotations["desktop_set_value"] is DESKTOP_INPUT

    result = mcp.tools["desktop_set_value"](
        hwnd=77,
        value="text",
        automation_id="field",
        max_depth=3,
    )
    assert result["args"]["hwnd"] == 77
    assert result["args"]["value"] == "text"
    assert result["args"]["automation_id"] == "field"
    assert result["args"]["max_depth"] == 3

from __future__ import annotations

from core.annotations import DESKTOP_INPUT
from tools.desktop_control import register_desktop_control_tools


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


class FakeDesktopService:
    def __init__(self) -> None:
        self.calls = []

    def control(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "ok": True,
            "action": kwargs["action"],
        }


def test_desktop_control_tool_is_registered_with_mutating_annotation() -> None:
    mcp = FakeMCP()
    service = FakeDesktopService()

    returned = register_desktop_control_tools(
        mcp,
        service=service,
    )

    assert returned is service
    assert set(mcp.tools) == {"desktop_control"}
    assert mcp.annotations["desktop_control"] is DESKTOP_INPUT


def test_desktop_control_forwards_screenshot_coordinate_metadata() -> None:
    mcp = FakeMCP()
    service = FakeDesktopService()
    register_desktop_control_tools(
        mcp,
        service=service,
    )

    result = mcp.tools["desktop_control"](
        action="click",
        monitor=2,
        x=640,
        y=400,
        source_width=1280,
        source_height=800,
        button="left",
        clicks=1,
        duration_ms=120,
    )

    assert result == {
        "ok": True,
        "action": "click",
    }
    call = service.calls[-1]
    assert call["monitor"] == 2
    assert call["x"] == 640
    assert call["y"] == 400
    assert call["source_width"] == 1280
    assert call["source_height"] == 800
    assert call["duration_ms"] == 120


def test_desktop_control_forwards_keyboard_actions() -> None:
    mcp = FakeMCP()
    service = FakeDesktopService()
    register_desktop_control_tools(
        mcp,
        service=service,
    )

    mcp.tools["desktop_control"](
        action="hotkey",
        keys="ctrl+shift+p",
        expected_foreground_hwnd=12345,
        expected_focused_automation_id="view_1021",
        expected_focused_class_name="OmniboxViewViews",
    )
    assert service.calls[-1]["action"] == "hotkey"
    assert service.calls[-1]["keys"] == "ctrl+shift+p"
    assert service.calls[-1]["expected_foreground_hwnd"] == 12345
    assert (
        service.calls[-1]["expected_focused_automation_id"]
        == "view_1021"
    )
    assert (
        service.calls[-1]["expected_focused_class_name"]
        == "OmniboxViewViews"
    )

    mcp.tools["desktop_control"](
        action="type",
        text="中文 input",
    )
    assert service.calls[-1]["action"] == "type"
    assert service.calls[-1]["text"] == "中文 input"

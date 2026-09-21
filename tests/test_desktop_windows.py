from __future__ import annotations

from core.annotations import DESKTOP_INPUT, READ_ONLY
from core.windowing import DesktopWindowService
from tools.desktop_windows import register_desktop_window_tools


class FakeAudit:
    def __init__(self) -> None:
        self.events = []

    def new_event_id(self) -> str:
        return "event-1"

    def record_attempt(self, **kwargs):
        self.events.append(("attempt", kwargs))

    def record_success(self, **kwargs):
        self.events.append(("success", kwargs))

    def record_failure(self, **kwargs):
        self.events.append(("failure", kwargs))


class FakeBackend:
    def __init__(self) -> None:
        self.foreground = 202
        self.activated = []
        self.bounds_updates = []

        self.items = [
            {
                "hwnd": 101,
                "title": "Editor - Notes",
                "class_name": "EditorWindow",
                "pid": 1,
                "thread_id": 11,
                "left": 10,
                "top": 20,
                "right": 410,
                "bottom": 320,
                "width": 400,
                "height": 300,
                "visible": True,
                "minimized": False,
                "maximized": False,
                "z_order": 0,
            },
            {
                "hwnd": 202,
                "title": "Search - Microsoft Edge",
                "class_name": "Chrome_WidgetWin_1",
                "pid": 2,
                "thread_id": 22,
                "left": 100,
                "top": 50,
                "right": 1200,
                "bottom": 900,
                "width": 1100,
                "height": 850,
                "visible": True,
                "minimized": False,
                "maximized": True,
                "z_order": 1,
            },
        ]

    def list_windows(self, *, visible_only, include_untitled):
        return [dict(item) for item in self.items]

    def get_window(self, hwnd):
        for item in self.items:
            if item["hwnd"] == hwnd:
                return dict(item)
        return None

    def foreground_hwnd(self):
        return self.foreground

    def activate(self, hwnd, *, restore, timeout_ms):
        self.activated.append(
            {
                "hwnd": hwnd,
                "restore": restore,
                "timeout_ms": timeout_ms,
            }
        )
        self.foreground = hwnd
        return True

    def set_bounds(self, hwnd, *, left, top, width, height, restore, timeout_ms):
        self.bounds_updates.append(
            {
                "hwnd": hwnd,
                "left": left,
                "top": top,
                "width": width,
                "height": height,
                "restore": restore,
                "timeout_ms": timeout_ms,
            }
        )
        for item in self.items:
            if item["hwnd"] == hwnd:
                item["left"] = left
                item["top"] = top
                item["right"] = left + width
                item["bottom"] = top + height
                item["width"] = width
                item["height"] = height
                item["minimized"] = False
                item["maximized"] = False
                return True
        return False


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
    def windows(self, **kwargs):
        return {"ok": True, "windows": [], "args": kwargs}

    def foreground_window(self):
        return {"ok": True, "window": None}

    def activate_window(self, **kwargs):
        return {"ok": True, "args": kwargs}

    def set_window_bounds(self, **kwargs):
        return {"ok": True, "args": kwargs}


def test_window_listing_marks_foreground_and_truncates() -> None:
    service = DesktopWindowService(
        audit=FakeAudit(),
        backend=FakeBackend(),
    )

    result = service.windows(max_results=1)

    assert result["ok"] is True
    assert result["foreground_hwnd"] == 202
    assert result["count"] == 1
    assert result["total_count"] == 2
    assert result["truncated"] is True
    assert result["windows"][0]["hwnd"] == 101
    assert result["windows"][0]["foreground"] is False


def test_foreground_window_returns_metadata() -> None:
    service = DesktopWindowService(
        audit=FakeAudit(),
        backend=FakeBackend(),
    )

    result = service.foreground_window()

    assert result["ok"] is True
    assert result["window"]["hwnd"] == 202
    assert result["window"]["foreground"] is True


def test_activate_window_by_hwnd_is_verified_and_audited() -> None:
    audit = FakeAudit()
    backend = FakeBackend()
    service = DesktopWindowService(
        audit=audit,
        backend=backend,
    )

    result = service.activate_window(
        hwnd=101,
        restore=True,
        timeout_ms=750,
    )

    assert result["ok"] is True
    assert result["hwnd"] == 101
    assert result["foreground"]["hwnd"] == 101
    assert backend.activated == [
        {
            "hwnd": 101,
            "restore": True,
            "timeout_ms": 750,
        }
    ]
    assert [phase for phase, _ in audit.events] == [
        "attempt",
        "success",
    ]


def test_set_window_bounds_is_verified_and_audited() -> None:
    audit = FakeAudit()
    backend = FakeBackend()
    service = DesktopWindowService(
        audit=audit,
        backend=backend,
    )

    result = service.set_window_bounds(
        hwnd=101,
        left=320,
        top=180,
        width=900,
        height=700,
        restore=True,
        timeout_ms=800,
    )

    assert result["ok"] is True
    assert result["hwnd"] == 101
    assert result["before"]["left"] == 10
    assert result["window"]["left"] == 320
    assert result["window"]["top"] == 180
    assert result["window"]["width"] == 900
    assert result["window"]["height"] == 700
    assert backend.bounds_updates == [
        {
            "hwnd": 101,
            "left": 320,
            "top": 180,
            "width": 900,
            "height": 700,
            "restore": True,
            "timeout_ms": 800,
        }
    ]
    assert [phase for phase, _ in audit.events] == [
        "attempt",
        "success",
    ]


def test_activate_window_rejects_ambiguous_title() -> None:
    backend = FakeBackend()
    backend.items[0]["title"] = "One - Microsoft Edge"
    service = DesktopWindowService(
        audit=FakeAudit(),
        backend=backend,
    )

    result = service.activate_window(
        title="Microsoft Edge",
        match="contains",
    )

    assert result["ok"] is False
    assert result["error_code"] == "ValueError"
    assert "ambiguous" in result["error"].lower()


def test_desktop_window_tools_have_expected_annotations_and_forwarding() -> None:
    mcp = FakeMCP()
    service = FakeToolService()

    returned = register_desktop_window_tools(
        mcp,
        service=service,
    )

    assert returned is service
    assert set(mcp.tools) == {
        "desktop_windows",
        "desktop_foreground_window",
        "desktop_activate_window",
        "desktop_set_window_bounds",
    }
    assert mcp.annotations["desktop_windows"] is READ_ONLY
    assert mcp.annotations["desktop_foreground_window"] is READ_ONLY
    assert mcp.annotations["desktop_activate_window"] is DESKTOP_INPUT
    assert mcp.annotations["desktop_set_window_bounds"] is DESKTOP_INPUT

    result = mcp.tools["desktop_activate_window"](
        hwnd=77,
        restore=False,
        timeout_ms=900,
    )
    assert result["args"]["hwnd"] == 77
    assert result["args"]["restore"] is False
    assert result["args"]["timeout_ms"] == 900


def test_desktop_set_window_bounds_tool_forwards_arguments() -> None:
    mcp = FakeMCP()
    service = FakeToolService()
    register_desktop_window_tools(mcp, service=service)

    result = mcp.tools["desktop_set_window_bounds"](
        hwnd=77,
        left=100,
        top=120,
        width=800,
        height=600,
        restore=True,
        timeout_ms=700,
    )

    assert result["args"]["hwnd"] == 77
    assert result["args"]["left"] == 100
    assert result["args"]["top"] == 120
    assert result["args"]["width"] == 800
    assert result["args"]["height"] == 600
    assert result["args"]["restore"] is True
    assert result["args"]["timeout_ms"] == 700

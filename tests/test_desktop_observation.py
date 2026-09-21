from __future__ import annotations

from pathlib import Path

from core.audit import MutationAuditLogger
from core.desktop import (
    DesktopService,
    ScreenGeometry,
    _capture_size,
)


def test_capture_size_preserves_aspect_ratio() -> None:
    assert _capture_size(1920, 1080, 1280) == (1280, 720)
    assert _capture_size(800, 600, 1280) == (800, 600)


def test_coordinate_mapping_from_capture_space(
    tmp_path: Path,
) -> None:
    service = DesktopService(
        audit=MutationAuditLogger(
            tmp_path / "desktop-audit.jsonl"
        )
    )
    geometry = ScreenGeometry(
        index=2,
        left=2560,
        top=0,
        width=1707,
        height=1067,
    )

    x, y = service._map_coordinate(
        geometry,
        640,
        400,
        source_width=1280,
        source_height=800,
    )

    assert 2560 <= x < 4267
    assert 0 <= y < 1067


def test_coordinate_mapping_rejects_partial_source_size(
    tmp_path: Path,
) -> None:
    service = DesktopService(
        audit=MutationAuditLogger(
            tmp_path / "desktop-audit.jsonl"
        )
    )
    geometry = ScreenGeometry(
        index=1,
        left=0,
        top=0,
        width=1920,
        height=1080,
    )

    try:
        service._map_coordinate(
            geometry,
            10,
            10,
            source_width=1280,
            source_height=0,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("partial source size must be rejected")

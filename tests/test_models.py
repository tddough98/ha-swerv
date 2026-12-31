"""Unit tests for SWERV Air data models and state helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.swerv.api import (
    SwervDeviceInfo,
    SwervDeviceState,
    SwervDeviceStatus,
    SwervTelemetry,
    parse_iso_timestamp,
)
from custom_components.swerv.const import (
    MODE_AUTO,
    MODE_DUAL_ERV,
    MODE_ERV,
    MODE_IN,
    MODE_OUT,
    PRESET_AUTO,
    PRESET_DUAL_ERV,
    PRESET_ERV,
    PRESET_IN,
    PRESET_OUT,
)


def _make_state(
    data: dict | None = None,
    *,
    online: bool = True,
    timestamp: str | None = "2026-12-31T02:00:00+00:00",
    with_telemetry: bool = True,
) -> SwervDeviceState:
    device = SwervDeviceInfo(
        id="db-1",
        golioth_device_id="test-device-id",
        name="My SWERV",
    )
    status = SwervDeviceStatus(
        golioth_device_id="test-device-id",
        online=online,
        versions={"esp": "0.21.0", "ui-tsd-fw": "0.11.0"},
    )
    telemetry = (
        SwervTelemetry(
            golioth_device_id="test-device-id",
            timestamp=parse_iso_timestamp(timestamp),
            data=data or {},
        )
        if with_telemetry
        else None
    )
    return SwervDeviceState(device=device, status=status, telemetry=telemetry)


@pytest.mark.parametrize(
    ("mode", "expected_preset"),
    [
        (MODE_ERV, PRESET_ERV),
        (MODE_IN, PRESET_IN),
        (MODE_OUT, PRESET_OUT),
        (MODE_DUAL_ERV, PRESET_DUAL_ERV),
        (MODE_AUTO, PRESET_AUTO),
    ],
)
def test_mode_mapping(mode: int, expected_preset: str) -> None:
    state = _make_state({"mode": mode, "speed": 50, "speed_ceiling": 50})
    assert state.preset_mode == expected_preset
    assert state.is_on is True
    assert state.target_percentage == 50


def test_auto_mode_idling_reports_on_with_ceiling_percentage() -> None:
    state = _make_state({"mode": MODE_AUTO, "speed": 0, "speed_ceiling": 70})
    assert state.is_on is True
    assert state.target_percentage == 70
    assert state.live_speed == 0
    assert state.speed_ceiling == 70


def test_auto_mode_zero_ceiling_reports_off() -> None:
    state = _make_state({"mode": MODE_AUTO, "speed": 0, "speed_ceiling": 0})
    assert state.is_on is False
    assert state.target_percentage == 0


def test_manual_mode_zero_speed_reports_off() -> None:
    state = _make_state({"mode": MODE_ERV, "speed": 0, "speed_ceiling": 0})
    assert state.is_on is False
    assert state.target_percentage == 0


def test_missing_telemetry_returns_none() -> None:
    state = _make_state(with_telemetry=False)
    assert state.is_on is None
    assert state.target_percentage is None
    assert state.preset_mode is None
    assert state.get_int("indoor_co2") is None
    assert state.get_float("indoor_temp") is None
    assert state.get_str("dir") is None
    assert state.firmware_version == "0.21.0"
    assert state.ui_firmware_version == "0.11.0"


def test_pending_command_overlays_stale_telemetry() -> None:
    cmd_time = datetime(2026, 12, 31, 2, 0, 10, tzinfo=timezone.utc)
    state = _make_state(
        {"mode": MODE_ERV, "speed": 30, "speed_ceiling": 30},
        timestamp="2026-12-31T02:00:05+00:00",
    )
    overlaid = state.with_pending_command(
        cmd_time,
        MODE_AUTO,
        75,
        ttl_seconds=15.0,
        now=cmd_time + timedelta(seconds=5),
    )
    assert overlaid.mode == MODE_AUTO
    assert overlaid.speed_ceiling == 75
    assert overlaid.target_percentage == 75
    assert overlaid.is_on is True
    # Original live speed retained when setting non-zero Auto ceiling.
    assert overlaid.live_speed == 30


def test_pending_command_ignored_when_telemetry_is_newer() -> None:
    cmd_time = datetime(2026, 12, 31, 2, 0, 10, tzinfo=timezone.utc)
    state = _make_state(
        {"mode": MODE_DUAL_ERV, "speed": 45, "speed_ceiling": 45},
        timestamp="2026-12-31T02:00:12+00:00",
    )
    result = state.with_pending_command(
        cmd_time,
        MODE_OUT,
        80,
        ttl_seconds=15.0,
        now=cmd_time + timedelta(seconds=5),
    )
    assert result.mode == MODE_DUAL_ERV
    assert result.target_percentage == 45


def test_pending_command_ignored_after_ttl() -> None:
    cmd_time = datetime(2026, 12, 31, 2, 0, 10, tzinfo=timezone.utc)
    state = _make_state(
        {"mode": MODE_ERV, "speed": 30, "speed_ceiling": 30},
        timestamp="2026-12-31T02:00:05+00:00",
    )
    result = state.with_pending_command(
        cmd_time,
        MODE_OUT,
        80,
        ttl_seconds=15.0,
        now=cmd_time + timedelta(seconds=20),
    )
    assert result.mode == MODE_ERV
    assert result.target_percentage == 30

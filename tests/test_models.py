"""Unit tests for SWERV Air data models and state helpers."""

from __future__ import annotations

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


def test_matches_command_auto_and_manual() -> None:
    auto_state = _make_state({"mode": MODE_AUTO, "speed": 25, "speed_ceiling": 75})
    assert auto_state.matches_command(MODE_AUTO, 75) is True
    assert auto_state.matches_command(MODE_AUTO, 50) is False
    assert auto_state.matches_command(MODE_ERV, 25) is False

    auto_off = _make_state({"mode": MODE_AUTO, "speed": 0, "speed_ceiling": 0})
    assert auto_off.matches_command(MODE_AUTO, 0) is True

    auto_stale_ceiling = _make_state({"mode": MODE_AUTO, "speed": 0, "speed_ceiling": 70})
    assert auto_stale_ceiling.matches_command(MODE_AUTO, 0) is False

    manual_state = _make_state({"mode": MODE_ERV, "speed": 40, "speed_ceiling": 40})
    assert manual_state.matches_command(MODE_ERV, 40) is True
    assert manual_state.matches_command(MODE_ERV, 60) is False


def test_with_command_overlay_preserves_auto_live_speed() -> None:
    state = _make_state({"mode": MODE_ERV, "speed": 30, "speed_ceiling": 30})
    overlaid = state.with_command_overlay(MODE_AUTO, 75)
    assert overlaid.mode == MODE_AUTO
    assert overlaid.speed_ceiling == 75
    assert overlaid.target_percentage == 75
    assert overlaid.is_on is True
    assert overlaid.live_speed == 30
    assert overlaid.telemetry_stale is False

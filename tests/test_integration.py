"""Integration tests exercising SWERV Air inside Home Assistant."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from functools import partial
import time
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.swerv import async_remove_config_entry_device
from custom_components.swerv.api import SwervApiClient
from custom_components.swerv.const import (
    CONF_POLL_INTERVAL,
    DOMAIN,
    MODE_AUTO,
    MODE_DUAL_ERV,
    MODE_ERV,
    PENDING_COMMAND_TTL_SECONDS,
    PRESET_AUTO,
    PRESET_DUAL_ERV,
    PRESET_ERV,
    STATUS_REFRESH_SECONDS,
)
from custom_components.swerv.diagnostics import async_get_config_entry_diagnostics
from tests.fake_server import FakeSwervServer, default_telemetry_data


def _client_factory(base_url: str):
    return partial(SwervApiClient, base_url=base_url, api_key="test-publishable-key")


@pytest.fixture
async def server(socket_enabled) -> FakeSwervServer:
    srv = FakeSwervServer()
    await srv.start()
    try:
        yield srv
    finally:
        await srv.stop()


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="SWERV (user@example.com)",
        data={CONF_EMAIL: "user@example.com", CONF_PASSWORD: "secret"},
        unique_id="user-uuid-123",
    )


def _fresh_ts() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _setup_integration(
    hass: HomeAssistant, server: FakeSwervServer, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    with patch(
        "custom_components.swerv.SwervApiClient", _client_factory(server.base_url)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_config_flow_user_reauth_reconfigure_and_options(
    hass: HomeAssistant, server: FakeSwervServer
) -> None:
    factory = _client_factory(server.base_url)
    with (
        patch("custom_components.swerv.config_flow.SwervApiClient", factory),
        patch("custom_components.swerv.SwervApiClient", factory),
    ):
        # User flow: invalid credentials
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "wrong"},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "invalid_auth"}

        # User flow: success
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "secret"},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        entry_id = result["result"].entry_id

        # Duplicate account aborts
        dup = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        dup = await hass.config_entries.flow.async_configure(
            dup["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "secret"},
        )
        assert dup["type"] is FlowResultType.ABORT
        assert dup["reason"] == "already_configured"

        # Reauth flow
        entry = hass.config_entries.async_get_entry(entry_id)
        assert entry is not None
        reauth = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_REAUTH, "entry_id": entry_id},
            data=entry.data,
        )
        assert reauth["type"] is FlowResultType.FORM
        assert reauth["step_id"] == "reauth_confirm"
        reauth = await hass.config_entries.flow.async_configure(
            reauth["flow_id"], {CONF_PASSWORD: "secret"}
        )
        assert reauth["type"] is FlowResultType.ABORT
        assert reauth["reason"] == "reauth_successful"
        await hass.async_block_till_done()

        # Reconfigure flow
        reconf = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry_id}
        )
        assert reconf["type"] is FlowResultType.FORM
        reconf = await hass.config_entries.flow.async_configure(
            reconf["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "secret"},
        )
        assert reconf["type"] is FlowResultType.ABORT
        assert reconf["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()

        # Options flow (OptionsFlowWithReload)
        opt = await hass.config_entries.options.async_init(entry_id)
        assert opt["type"] is FlowResultType.FORM
        opt = await hass.config_entries.options.async_configure(
            opt["flow_id"], {CONF_POLL_INTERVAL: 60}
        )
        assert opt["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert entry.options[CONF_POLL_INTERVAL] == 60


async def test_setup_entities_and_unload(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id", timestamp=_fresh_ts()
    )
    await _setup_integration(hass, server, config_entry)

    fan_state = hass.states.get("fan.bedroom_swerv")
    assert fan_state is not None
    assert fan_state.state == STATE_ON
    assert fan_state.attributes["percentage"] == 70
    assert fan_state.attributes["preset_mode"] == PRESET_AUTO
    # Duplicate sensor attributes removed from fan entity.
    assert "rpm1" not in fan_state.attributes
    assert "airflow_direction" not in fan_state.attributes

    ent_reg = er.async_get(hass)
    # Core sensors enabled by default.
    for key in ("co2", "humidity", "temperature", "fan_speed", "speed_ceiling"):
        entity_id = ent_reg.async_get_entity_id("sensor", DOMAIN, f"test-device-id_{key}")
        assert entity_id is not None
        assert ent_reg.async_get(entity_id).disabled_by is None

    # Noisy diagnostics disabled by default.
    for key in (
        "co2_instantaneous",
        "humidity_instantaneous",
        "co2_peak",
        "co2_frc",
        "rpm1",
        "rpm3",
        "airflow_direction",
        "thermistor_1",
        "ui_firmware",
    ):
        entity_id = ent_reg.async_get_entity_id("sensor", DOMAIN, f"test-device-id_{key}")
        assert entity_id is not None
        assert ent_reg.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION

    assert hass.states.get("binary_sensor.bedroom_swerv_connectivity").state == STATE_ON

    # hw_version should not store display firmware.
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_device(identifiers={(DOMAIN, "test-device-id")})
    assert device is not None
    assert device.sw_version == "0.21.0"
    assert device.hw_version is None

    # Diagnostics redact sensitive fields including device name.
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diag["entry"][CONF_EMAIL] == "**REDACTED**"
    assert diag["entry"][CONF_PASSWORD] == "**REDACTED**"
    assert diag["devices"][0]["name"] == "**REDACTED**"

    assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_command_overlay_value_confirmation_and_failure_isolation(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id",
        mode=MODE_ERV,
        speed=30,
        speed_ceiling=30,
        timestamp=_fresh_ts(),
    )
    await _setup_integration(hass, server, config_entry)
    coordinator = config_entry.runtime_data

    # Server returns applied mode/speed that differs slightly from request (clamped/adjusted).
    server.applied_override = {"mode": MODE_AUTO, "speed": 75}
    await hass.services.async_call(
        "fan",
        "set_preset_mode",
        {"entity_id": "fan.bedroom_swerv", "preset_mode": PRESET_AUTO},
        blocking=True,
    )
    fan_state = hass.states.get("fan.bedroom_swerv")
    assert fan_state.attributes["preset_mode"] == PRESET_AUTO
    assert fan_state.attributes["percentage"] == 75

    # Stale telemetry (even with a newer timestamp!) still keeps overlay until values match.
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id",
        mode=MODE_ERV,
        speed=30,
        speed_ceiling=30,
        timestamp=_fresh_ts(),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("fan.bedroom_swerv").attributes["percentage"] == 75
    assert "test-device-id" in coordinator._pending_commands  # noqa: SLF001

    # Confirming telemetry clears pending overlay.
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id",
        mode=MODE_AUTO,
        speed=40,
        speed_ceiling=75,
        timestamp=_fresh_ts(),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert "test-device-id" not in coordinator._pending_commands  # noqa: SLF001
    assert hass.states.get("fan.bedroom_swerv").attributes["percentage"] == 75

    # Issue another command, fail telemetry fetch, and expire TTL: raw ERV(30) must return!
    server.applied_override = None
    await hass.services.async_call(
        "fan",
        "set_percentage",
        {"entity_id": "fan.bedroom_swerv", "percentage": 90},
        blocking=True,
    )
    assert hass.states.get("fan.bedroom_swerv").attributes["percentage"] == 90
    server.telemetry_error_by_device["test-device-id"] = 500
    coordinator._pending_commands["test-device-id"] = (  # noqa: SLF001
        time.monotonic() - PENDING_COMMAND_TTL_SECONDS - 1,
        MODE_AUTO,
        90,
    )
    # Add a second healthy device so the coordinator poll succeeds overall.
    server.devices.append(
        {"id": "db-id-2", "golioth_device_id": "dev-2", "home_id": "home-id-1", "name": "Office"}
    )
    server.telemetry_by_device["dev-2"] = default_telemetry_data("dev-2", timestamp=_fresh_ts())
    coordinator._last_device_list_refresh = 0.0  # noqa: SLF001
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("fan.bedroom_swerv").attributes["percentage"] == 75


async def test_concurrent_fan_commands_compose_cleanly(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id", mode=MODE_ERV, speed=30, speed_ceiling=30, timestamp=_fresh_ts()
    )
    await _setup_integration(hass, server, config_entry)
    server.set_state_delay = 0.05

    await asyncio.gather(
        hass.services.async_call(
            "fan",
            "set_preset_mode",
            {"entity_id": "fan.bedroom_swerv", "preset_mode": PRESET_DUAL_ERV},
            blocking=True,
        ),
        hass.services.async_call(
            "fan",
            "set_percentage",
            {"entity_id": "fan.bedroom_swerv", "percentage": 80},
            blocking=True,
        ),
    )
    # Both mode and speed compose into the final command rather than clobbering each other.
    assert server.set_state_history[-1]["mode"] == MODE_DUAL_ERV
    assert server.set_state_history[-1]["speed"] == 80


async def test_multidevice_403_and_missing_status_and_dynamic_add_remove(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.devices = []
    server.statuses = []
    await _setup_integration(hass, server, config_entry)
    coordinator = config_entry.runtime_data
    assert hass.states.get("fan.bedroom_swerv") is None

    # Device appears dynamically after empty setup.
    server.devices = [
        {"id": "db-1", "golioth_device_id": "dev-1", "name": "Room One"},
        {"id": "db-2", "golioth_device_id": "dev-2", "name": "Room Two"},
    ]
    server.statuses = [
        {"golioth_device_id": "dev-1", "online": True, "versions": {"esp": "0.21.0"}},
        {"golioth_device_id": "dev-2", "online": True, "versions": {"esp": "0.21.0"}},
    ]
    server.telemetry_by_device = {
        "dev-1": default_telemetry_data("dev-1", timestamp=_fresh_ts()),
        "dev-2": default_telemetry_data("dev-2", timestamp=_fresh_ts()),
    }
    coordinator._last_device_list_refresh = 0.0  # noqa: SLF001
    coordinator._last_status_refresh = 0.0  # noqa: SLF001
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("fan.room_one").state == STATE_ON
    assert hass.states.get("fan.room_two").state == STATE_ON

    # Single-device 403 does not trigger reauth and isolates telemetry failure after 3 attempts.
    server.telemetry_error_by_device["dev-1"] = 403
    for attempt in range(3):
        if attempt == 2:
            # Advance past per-device backoff for the 3rd attempt.
            coordinator._telemetry_next_attempt_mono["dev-1"] = 0.0  # noqa: SLF001
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    # Fan stays controllable (unknown state, not unavailable) while status confirms online=True; sensors go unavailable.
    assert hass.states.get("fan.room_one").state == STATE_UNKNOWN
    assert hass.states.get("sensor.room_one_co2").state == STATE_UNAVAILABLE
    assert hass.states.get("fan.room_two").state == STATE_ON
    assert hass.states.get("sensor.room_two_co2").state == "760"
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 0

    # Missing device in status response does NOT keep stale online=True.
    server.statuses = [
        {"golioth_device_id": "dev-2", "online": True, "versions": {"esp": "0.21.0"}}
    ]
    coordinator._last_status_refresh = time.monotonic() - STATUS_REFRESH_SECONDS - 1  # noqa: SLF001
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.room_one_connectivity").state == STATE_UNKNOWN
    assert hass.states.get("fan.room_one").state == STATE_UNAVAILABLE
    assert hass.states.get("binary_sensor.room_two_connectivity").state == STATE_ON

    # Removed device can be deleted; active device cannot.
    dev_reg = dr.async_get(hass)
    dev1 = dev_reg.async_get_device(identifiers={(DOMAIN, "dev-1")})
    dev2 = dev_reg.async_get_device(identifiers={(DOMAIN, "dev-2")})
    server.devices = [{"id": "db-2", "golioth_device_id": "dev-2", "name": "Room Two"}]
    coordinator._last_device_list_refresh = 0.0  # noqa: SLF001
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert await async_remove_config_entry_device(hass, config_entry, dev1) is True
    assert await async_remove_config_entry_device(hass, config_entry, dev2) is False


async def test_unknown_mode_still_allows_turn_off_and_command_errors(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id", mode=5, speed=45, speed_ceiling=45, timestamp=_fresh_ts()
    )
    await _setup_integration(hass, server, config_entry)

    # Unknown mode 5 falls back cleanly to a valid mode so turn_off succeeds.
    await hass.services.async_call(
        "fan", "turn_off", {"entity_id": "fan.bedroom_swerv"}, blocking=True
    )
    assert server.set_state_history[-1]["speed"] == 0
    assert server.set_state_history[-1]["mode"] in (0, 1, 2, 3, 4)

    # Command 500 surfaces as HomeAssistantError.
    server.set_state_status = 500
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "fan", "turn_on", {"entity_id": "fan.bedroom_swerv"}, blocking=True
        )
    server.set_state_status = None

    # Stale telemetry timestamp marks sensors unavailable while online fan stays controllable.
    config_entry.runtime_data._pending_commands.clear()  # noqa: SLF001
    old_ts = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id", timestamp=old_ts
    )
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bedroom_swerv_co2").state == STATE_UNAVAILABLE
    assert hass.states.get("fan.bedroom_swerv").state == STATE_ON
    assert hass.states.get("binary_sensor.bedroom_swerv_connectivity").state == STATE_ON


async def test_telemetry_502_degraded_mode_online_allows_control_and_diagnostics(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.telemetry_error_by_device["test-device-id"] = 502
    server.telemetry_error_body_by_device["test-device-id"] = {"error": "golioth bad gateway"}
    await _setup_integration(hass, server, config_entry)
    coordinator = config_entry.runtime_data

    assert hass.states.get("binary_sensor.bedroom_swerv_connectivity").state == STATE_ON
    assert hass.states.get("fan.bedroom_swerv").state == STATE_UNKNOWN

    # Attempt 2 enters backoff; attempt 3 (while backed off) skips telemetry call.
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    calls_after_second = server.telemetry_calls
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert server.telemetry_calls == calls_after_second

    # Fan command still reaches set-device-state and clears telemetry backoff.
    await hass.services.async_call(
        "fan",
        "turn_on",
        {"entity_id": "fan.bedroom_swerv", "preset_mode": PRESET_ERV, "percentage": 60},
        blocking=True,
    )
    assert server.set_state_history[-1] == {
        "golioth_device_id": "test-device-id",
        "mode": MODE_ERV,
        "speed": 60,
    }
    assert "test-device-id" not in coordinator._telemetry_next_attempt_mono  # noqa: SLF001

    # Third failure after backoff reset marks sensors unavailable; diagnostics records error.
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bedroom_swerv_co2").state == STATE_UNAVAILABLE
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    dev_diag = diag["devices"][0]
    assert dev_diag["online"] is True
    assert dev_diag["consecutive_telemetry_failures"] == 3
    assert "golioth bad gateway" in dev_diag["last_telemetry_error"]
    assert "last_seen_offline" in dev_diag

    # Recovery clears error and backoff and restores telemetry sensors.
    server.telemetry_error_by_device.pop("test-device-id")
    server.telemetry_by_device["test-device-id"] = default_telemetry_data(
        "test-device-id", timestamp=_fresh_ts()
    )
    coordinator._telemetry_next_attempt_mono["test-device-id"] = 0.0  # noqa: SLF001
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bedroom_swerv_co2").state == "760"
    assert coordinator.get_consecutive_failures("test-device-id") == 0
    assert coordinator.get_last_telemetry_error("test-device-id") is None


async def test_telemetry_502_with_offline_status_marks_fan_unavailable(
    hass: HomeAssistant, server: FakeSwervServer, config_entry: MockConfigEntry
) -> None:
    server.telemetry_error_by_device["test-device-id"] = 502
    server.statuses[0]["online"] = False
    server.statuses[0]["last_seen_offline"] = "2026-12-31T23:15:00Z"
    await _setup_integration(hass, server, config_entry)

    assert hass.states.get("binary_sensor.bedroom_swerv_connectivity").state == STATE_OFF
    assert hass.states.get("fan.bedroom_swerv").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.bedroom_swerv_co2").state == STATE_UNAVAILABLE
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diag["devices"][0]["online"] is False
    assert diag["devices"][0]["last_seen_offline"] == "2026-12-31T23:15:00+00:00"

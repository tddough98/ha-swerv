"""Diagnostics support for SWERV Air."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant

if TYPE_CHECKING:
    from . import SwervConfigEntry

TO_REDACT = {
    CONF_EMAIL,
    CONF_PASSWORD,
    "access_token",
    "refresh_token",
    "email",
    "password",
    "name",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SwervConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a SWERV Air config entry."""
    coordinator = entry.runtime_data
    devices: list[dict[str, Any]] = []
    for state in (coordinator.data or {}).values():
        devices.append(
            async_redact_data(
                {
                    "name": state.device.name,
                    "online": state.online,
                    "telemetry_stale": state.telemetry_stale,
                    "versions": state.status.versions if state.status else {},
                    "last_seen_online": (
                        state.status.last_seen_online.isoformat()
                        if state.status and state.status.last_seen_online
                        else None
                    ),
                    "last_seen_offline": (
                        state.status.last_seen_offline.isoformat()
                        if state.status and state.status.last_seen_offline
                        else None
                    ),
                    "last_report": (
                        state.status.last_report.isoformat()
                        if state.status and state.status.last_report
                        else None
                    ),
                    "consecutive_telemetry_failures": coordinator.get_consecutive_failures(
                        state.golioth_device_id
                    ),
                    "last_telemetry_error": coordinator.get_last_telemetry_error(
                        state.golioth_device_id
                    ),
                    "telemetry_time": (
                        state.telemetry.timestamp.isoformat()
                        if state.telemetry and state.telemetry.timestamp
                        else None
                    ),
                    "telemetry_data": state.telemetry.data if state.telemetry else {},
                },
                TO_REDACT,
            )
        )

    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "devices": devices,
    }

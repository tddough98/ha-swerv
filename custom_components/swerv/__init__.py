"""The SWERV Air integration."""

from __future__ import annotations

from typing import TypeAlias

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry

from .api import SwervApiClient
from .const import CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL, DOMAIN
from .coordinator import SwervDataUpdateCoordinator

SwervConfigEntry: TypeAlias = ConfigEntry[SwervDataUpdateCoordinator]

PLATFORMS: list[Platform] = [
    Platform.FAN,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: SwervConfigEntry) -> bool:
    """Set up SWERV Air from a config entry."""
    session = async_get_clientsession(hass)
    client = SwervApiClient(
        session,
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
    )
    poll_interval = int(entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
    coordinator = SwervDataUpdateCoordinator(hass, entry, client, poll_interval)

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SwervConfigEntry) -> bool:
    """Unload a SWERV Air config entry."""
    coordinator = entry.runtime_data
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await coordinator.async_shutdown()
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SwervConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow removing devices that are no longer present on the account."""
    coordinator = config_entry.runtime_data
    active_ids = set(coordinator.data or {})
    return not any(
        identifier[0] == DOMAIN and identifier[1] in active_ids
        for identifier in device_entry.identifiers
    )

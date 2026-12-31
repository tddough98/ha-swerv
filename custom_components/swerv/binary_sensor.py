"""Binary sensor platform for SWERV Air."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import SwervDataUpdateCoordinator
from .entity import SwervEntity

if TYPE_CHECKING:
    from . import SwervConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SwervConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up SWERV Air binary sensor entities from a config entry."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new_devices() -> None:
        new_entities: list[SwervOnlineBinarySensor] = []
        for device_id in coordinator.data or {}:
            if device_id not in known_devices:
                known_devices.add(device_id)
                new_entities.append(SwervOnlineBinarySensor(coordinator, device_id))
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_devices))


class SwervOnlineBinarySensor(SwervEntity, BinarySensorEntity):
    """Connectivity sensor reporting whether the SWERV unit is online."""

    _attr_translation_key = "connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: SwervDataUpdateCoordinator,
        golioth_device_id: str,
    ) -> None:
        super().__init__(coordinator, golioth_device_id)
        self._attr_unique_id = f"{golioth_device_id}_connectivity"

    @property
    def available(self) -> bool:
        """Stay available when the unit itself is offline so state reports disconnected."""
        return self.coordinator.last_update_success and self.device_state is not None

    @property
    def is_on(self) -> bool | None:
        """Return True if the SWERV unit is connected to SWERV cloud."""
        state = self.device_state
        return state.online if state is not None else None

"""Base entity for SWERV Air."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SwervDeviceState
from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import SwervDataUpdateCoordinator


class SwervEntity(CoordinatorEntity[SwervDataUpdateCoordinator]):
    """Base class for entities belonging to a SWERV Window ERV."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SwervDataUpdateCoordinator,
        golioth_device_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._golioth_device_id = golioth_device_id

    @property
    def device_state(self) -> SwervDeviceState | None:
        """Return the latest state object for this device."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get(self._golioth_device_id)

    @property
    def device_info(self) -> DeviceInfo:
        """Return Home Assistant device registry info."""
        state = self.device_state
        name = state.device.name if state is not None else "SWERV"
        sw_version = state.firmware_version if state is not None else None
        hw_version = state.ui_firmware_version if state is not None else None
        return DeviceInfo(
            identifiers={(DOMAIN, self._golioth_device_id)},
            name=name,
            manufacturer=MANUFACTURER,
            model=MODEL,
            sw_version=sw_version,
            hw_version=hw_version,
        )

    @property
    def available(self) -> bool:
        """Return True if coordinator succeeded and device is not reported offline."""
        state = self.device_state
        return super().available and state is not None and state.online is not False

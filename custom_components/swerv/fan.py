"""Fan platform for SWERV Air."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import SwervDeviceState
from .const import (
    DEFAULT_TURN_ON_SPEED,
    MODE_AUTO,
    MODE_ERV,
    MODE_INT_TO_PRESET,
    PRESET_MODES,
    PRESET_TO_MODE_INT,
)
from .coordinator import SwervDataUpdateCoordinator
from .entity import SwervEntity

if TYPE_CHECKING:
    from . import SwervConfigEntry

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SwervConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up SWERV Air fan entities from a config entry."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new_devices() -> None:
        new_entities: list[SwervFan] = []
        for device_id in coordinator.data or {}:
            if device_id not in known_devices:
                known_devices.add(device_id)
                new_entities.append(SwervFan(coordinator, device_id))
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_devices))


class SwervFan(SwervEntity, FanEntity):
    """Representation of a SWERV Window ERV as a Home Assistant fan."""

    _attr_name = None
    _attr_translation_key = "erv"
    _attr_preset_modes = PRESET_MODES
    _attr_speed_count = 20
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.TURN_ON
    )

    def __init__(
        self,
        coordinator: SwervDataUpdateCoordinator,
        golioth_device_id: str,
    ) -> None:
        super().__init__(coordinator, golioth_device_id)
        self._attr_unique_id = f"{golioth_device_id}_fan"
        self._last_speed = DEFAULT_TURN_ON_SPEED
        self._last_mode = MODE_AUTO
        self._record_last_active_state()

    def _record_last_active_state(self) -> None:
        state = self.device_state
        if state is None:
            return
        if state.mode is not None and state.mode in MODE_INT_TO_PRESET:
            self._last_mode = state.mode
        percentage = state.target_percentage
        if percentage is not None and percentage > 0:
            self._last_speed = percentage

    @callback
    def _handle_coordinator_update(self) -> None:
        self._record_last_active_state()
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """Stay controllable when cloud status confirms online even if telemetry fails."""
        state = self.device_state
        if not super(SwervEntity, self).available or state is None:
            return False
        if state.online is False:
            return False
        if state.online is True:
            return True
        return not state.telemetry_stale

    @property
    def is_on(self) -> bool | None:
        """Return True if the ERV is running."""
        state = self.device_state
        return state.is_on if state is not None else None

    @property
    def percentage(self) -> int | None:
        """Return the current speed percentage (speed limit in Auto mode)."""
        state = self.device_state
        return state.target_percentage if state is not None else None

    @property
    def preset_mode(self) -> str | None:
        """Return the current operating mode."""
        state = self.device_state
        return state.preset_mode if state is not None else None

    def _mode_from_state(self, state: SwervDeviceState | None) -> int:
        if state is not None and state.mode in MODE_INT_TO_PRESET:
            return state.mode
        if self._last_mode in MODE_INT_TO_PRESET:
            return self._last_mode
        return MODE_ERV

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the SWERV unit."""
        if preset_mode is not None and preset_mode not in PRESET_TO_MODE_INT:
            raise ValueError(f"Unsupported preset mode: {preset_mode}")

        def _resolve(state: SwervDeviceState | None) -> tuple[int, int]:
            mode = (
                PRESET_TO_MODE_INT[preset_mode]
                if preset_mode is not None
                else self._mode_from_state(state)
            )
            speed = (
                max(0, min(100, int(percentage)))
                if percentage is not None
                else (self._last_speed or DEFAULT_TURN_ON_SPEED)
            )
            if speed > 0:
                self._last_speed = speed
            self._last_mode = mode
            return mode, speed

        await self.coordinator.async_command_device(self._golioth_device_id, _resolve)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the SWERV unit by setting speed to 0 while preserving mode."""

        def _resolve(state: SwervDeviceState | None) -> tuple[int, int]:
            return self._mode_from_state(state), 0

        await self.coordinator.async_command_device(self._golioth_device_id, _resolve)

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the fan speed percentage (or ceiling in Auto mode)."""
        speed = max(0, min(100, int(percentage)))

        def _resolve(state: SwervDeviceState | None) -> tuple[int, int]:
            mode = self._mode_from_state(state)
            if speed > 0:
                self._last_speed = speed
            return mode, speed

        await self.coordinator.async_command_device(self._golioth_device_id, _resolve)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Switch operating mode, starting the unit if it is currently off."""
        if preset_mode not in PRESET_TO_MODE_INT:
            raise ValueError(f"Unsupported preset mode: {preset_mode}")
        mode = PRESET_TO_MODE_INT[preset_mode]

        def _resolve(state: SwervDeviceState | None) -> tuple[int, int]:
            current_pct = state.target_percentage if state is not None else None
            speed = (
                current_pct
                if current_pct and current_pct > 0
                else (self._last_speed or DEFAULT_TURN_ON_SPEED)
            )
            self._last_mode = mode
            self._last_speed = speed
            return mode, speed

        await self.coordinator.async_command_device(self._golioth_device_id, _resolve)

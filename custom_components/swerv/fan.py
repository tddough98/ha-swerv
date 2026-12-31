"""Fan platform for SWERV Air."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DEFAULT_TURN_ON_SPEED,
    MODE_AUTO,
    MODE_ERV,
    PRESET_MODES,
    PRESET_TO_MODE_INT,
)
from .coordinator import SwervDataUpdateCoordinator
from .entity import SwervEntity

if TYPE_CHECKING:
    from . import SwervConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SwervConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up SWERV Air fan entities from a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(
        SwervFan(coordinator, device_id) for device_id in coordinator.data
    )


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
        if state.mode is not None:
            self._last_mode = state.mode
        percentage = state.target_percentage
        if percentage is not None and percentage > 0:
            self._last_speed = percentage

    @callback
    def _handle_coordinator_update(self) -> None:
        self._record_last_active_state()
        super()._handle_coordinator_update()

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

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose additional live fan diagnostics on the fan entity."""
        state = self.device_state
        if state is None:
            return {}
        return {
            "live_speed": state.live_speed,
            "speed_ceiling": state.speed_ceiling,
            "airflow_direction": state.get_str("dir"),
            "rpm1": state.get_int("rpm1"),
            "rpm3": state.get_int("rpm3"),
        }

    def _current_mode_or_default(self) -> int:
        state = self.device_state
        if state is not None and state.mode is not None:
            return state.mode
        if self._last_mode in PRESET_TO_MODE_INT.values():
            return self._last_mode
        return MODE_ERV

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the SWERV unit."""
        if preset_mode is not None:
            if preset_mode not in PRESET_TO_MODE_INT:
                raise ValueError(f"Unsupported preset mode: {preset_mode}")
            mode = PRESET_TO_MODE_INT[preset_mode]
        else:
            mode = self._current_mode_or_default()

        if percentage is not None:
            speed = max(0, min(100, int(percentage)))
        else:
            speed = self._last_speed or DEFAULT_TURN_ON_SPEED

        if speed > 0:
            self._last_speed = speed
        self._last_mode = mode
        await self.coordinator.async_set_device_state(
            self._golioth_device_id, mode, speed
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the SWERV unit by setting speed to 0 while preserving mode."""
        mode = self._current_mode_or_default()
        await self.coordinator.async_set_device_state(
            self._golioth_device_id, mode, 0
        )

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the fan speed percentage (or ceiling in Auto mode)."""
        speed = max(0, min(100, int(percentage)))
        mode = self._current_mode_or_default()
        if speed > 0:
            self._last_speed = speed
        await self.coordinator.async_set_device_state(
            self._golioth_device_id, mode, speed
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Switch operating mode, starting the unit if it is currently off."""
        if preset_mode not in PRESET_TO_MODE_INT:
            raise ValueError(f"Unsupported preset mode: {preset_mode}")
        mode = PRESET_TO_MODE_INT[preset_mode]
        state = self.device_state
        current_pct = state.target_percentage if state is not None else None
        speed = current_pct if current_pct and current_pct > 0 else (self._last_speed or DEFAULT_TURN_ON_SPEED)
        self._last_mode = mode
        self._last_speed = speed
        await self.coordinator.async_set_device_state(
            self._golioth_device_id, mode, speed
        )

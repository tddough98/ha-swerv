"""DataUpdateCoordinator for SWERV Air."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    SwervApiClient,
    SwervAuthError,
    SwervDeviceInfo,
    SwervDeviceState,
    SwervDeviceStatus,
    SwervError,
    SwervTelemetry,
)
from .const import (
    DEVICE_LIST_REFRESH_SECONDS,
    DOMAIN,
    PENDING_COMMAND_TTL_SECONDS,
    POST_COMMAND_REFRESH_DELAY,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


class SwervDataUpdateCoordinator(DataUpdateCoordinator[dict[str, SwervDeviceState]]):
    """Coordinator polling SWERV Air device status and telemetry."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        client: SwervApiClient,
        poll_interval_seconds: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=poll_interval_seconds),
        )
        self.client = client
        self._devices: list[SwervDeviceInfo] = []
        self._last_device_list_refresh: float = 0.0
        self._pending_commands: dict[str, tuple[datetime, int, int]] = {}
        self._delayed_refresh_tasks: dict[str, asyncio.TimerHandle] = {}

    def _apply_pending(
        self, state: SwervDeviceState, now: datetime
    ) -> SwervDeviceState:
        device_id = state.golioth_device_id
        pending = self._pending_commands.get(device_id)
        if pending is None:
            return state
        command_time, mode, speed = pending
        updated = state.with_pending_command(
            command_time,
            mode,
            speed,
            PENDING_COMMAND_TTL_SECONDS,
            now=now,
        )
        if (now - command_time).total_seconds() > PENDING_COMMAND_TTL_SECONDS:
            self._pending_commands.pop(device_id, None)
        elif (
            state.telemetry is not None
            and state.telemetry.timestamp is not None
            and state.telemetry.timestamp > command_time
        ):
            self._pending_commands.pop(device_id, None)
        return updated

    async def _async_update_data(self) -> dict[str, SwervDeviceState]:
        try:
            now_mono = time.monotonic()
            if (
                not self._devices
                or now_mono - self._last_device_list_refresh >= DEVICE_LIST_REFRESH_SECONDS
            ):
                self._devices = await self.client.async_get_devices()
                self._last_device_list_refresh = now_mono

            if not self._devices:
                return {}

            statuses = await self.client.async_get_devices_status()
            telemetry_results = await asyncio.gather(
                *(
                    self.client.async_get_telemetry(device.golioth_device_id)
                    for device in self._devices
                ),
                return_exceptions=True,
            )
        except SwervAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SwervError as err:
            raise UpdateFailed(str(err)) from err

        previous_data = self.data or {}
        now_utc = datetime.now(timezone.utc)
        states: dict[str, SwervDeviceState] = {}
        successes = 0
        last_error: BaseException | None = None

        for device, telemetry_result in zip(self._devices, telemetry_results, strict=True):
            device_id = device.golioth_device_id
            status: SwervDeviceStatus | None = statuses.get(device_id)
            prev_state = previous_data.get(device_id)

            if isinstance(telemetry_result, SwervAuthError):
                raise ConfigEntryAuthFailed(str(telemetry_result)) from telemetry_result
            if isinstance(telemetry_result, BaseException):
                last_error = telemetry_result
                _LOGGER.debug(
                    "Failed to fetch telemetry for SWERV device %s: %s",
                    device_id,
                    telemetry_result,
                )
                telemetry: SwervTelemetry | None = prev_state.telemetry if prev_state else None
            else:
                successes += 1
                telemetry = telemetry_result

            state = SwervDeviceState(
                device=device,
                status=status if status is not None else (prev_state.status if prev_state else None),
                telemetry=telemetry,
            )
            states[device_id] = self._apply_pending(state, now_utc)

        if successes == 0 and last_error is not None:
            raise UpdateFailed(f"Failed to fetch SWERV telemetry: {last_error}") from last_error

        return states

    async def async_set_device_state(
        self, golioth_device_id: str, mode: int, speed: int
    ) -> dict[str, Any]:
        """Send a state command, patch optimistic state, and schedule a refresh."""
        clamped_speed = max(0, min(100, int(round(speed))))
        try:
            response = await self.client.async_set_device_state(
                golioth_device_id, mode, clamped_speed
            )
        except SwervAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err

        command_time = datetime.now(timezone.utc)
        self._pending_commands[golioth_device_id] = (command_time, mode, clamped_speed)

        current_data = dict(self.data or {})
        existing = current_data.get(golioth_device_id)
        if existing is not None:
            current_data[golioth_device_id] = existing.with_pending_command(
                command_time,
                mode,
                clamped_speed,
                PENDING_COMMAND_TTL_SECONDS,
                now=command_time,
            )
            self.async_set_updated_data(current_data)

        self._schedule_delayed_refresh(golioth_device_id)
        return response

    def _schedule_delayed_refresh(self, golioth_device_id: str) -> None:
        existing = self._delayed_refresh_tasks.pop(golioth_device_id, None)
        if existing is not None:
            existing.cancel()

        def _trigger_refresh() -> None:
            self._delayed_refresh_tasks.pop(golioth_device_id, None)
            self.hass.async_create_task(self.async_request_refresh())

        self._delayed_refresh_tasks[golioth_device_id] = self.hass.loop.call_later(
            POST_COMMAND_REFRESH_DELAY, _trigger_refresh
        )

    async def async_shutdown(self) -> None:
        """Cancel any scheduled post-command refresh timers."""
        for handle in self._delayed_refresh_tasks.values():
            handle.cancel()
        self._delayed_refresh_tasks.clear()
        await super().async_shutdown()

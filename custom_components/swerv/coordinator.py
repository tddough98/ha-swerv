"""DataUpdateCoordinator for SWERV Air."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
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
    MAX_CONSECUTIVE_FAILURES,
    MAX_TELEMETRY_BACKOFF_SECONDS,
    MODE_INT_TO_PRESET,
    PENDING_COMMAND_TTL_SECONDS,
    POST_COMMAND_FINAL_REFRESH_DELAY,
    POST_COMMAND_REFRESH_DELAY,
    STALE_TELEMETRY_SECONDS,
    STATUS_REFRESH_SECONDS,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


def _valid_int_in(value: Any, allowed: set[int] | None = None) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if allowed is not None and value not in allowed:
        return None
    return value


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
        self._raw_statuses: dict[str, SwervDeviceStatus] = {}
        self._raw_telemetry: dict[str, SwervTelemetry] = {}
        self._consecutive_failures: dict[str, int] = {}
        self._last_telemetry_errors: dict[str, str] = {}
        self._telemetry_next_attempt_mono: dict[str, float] = {}
        self._pending_commands: dict[str, tuple[float, int, int]] = {}
        self._device_locks: dict[str, asyncio.Lock] = {}
        self._delayed_refresh_tasks: dict[str, list[asyncio.TimerHandle]] = {}
        self._last_device_list_refresh: float = 0.0
        self._last_status_refresh: float = 0.0
        self._poll_interval_seconds = poll_interval_seconds

    def get_consecutive_failures(self, golioth_device_id: str) -> int:
        """Return consecutive telemetry fetch failures for a device."""
        return self._consecutive_failures.get(golioth_device_id, 0)

    def get_last_telemetry_error(self, golioth_device_id: str) -> str | None:
        """Return the last telemetry error message for a device, if any."""
        return self._last_telemetry_errors.get(golioth_device_id)

    def _get_device_lock(self, golioth_device_id: str) -> asyncio.Lock:
        lock = self._device_locks.get(golioth_device_id)
        if lock is None:
            lock = asyncio.Lock()
            self._device_locks[golioth_device_id] = lock
        return lock

    def _prune_removed_devices(self, active_ids: set[str]) -> None:
        for store in (
            self._raw_statuses,
            self._raw_telemetry,
            self._consecutive_failures,
            self._last_telemetry_errors,
            self._telemetry_next_attempt_mono,
            self._pending_commands,
            self._device_locks,
        ):
            for device_id in list(store):
                if device_id not in active_ids:
                    store.pop(device_id, None)
        for device_id in list(self._delayed_refresh_tasks):
            if device_id not in active_ids:
                self._cancel_delayed_refreshes(device_id)

    def _build_device_state(
        self,
        device: SwervDeviceInfo,
        now_mono: float,
        now_utc: datetime,
    ) -> SwervDeviceState:
        device_id = device.golioth_device_id
        status = self._raw_statuses.get(device_id)
        telemetry = self._raw_telemetry.get(device_id)
        failures = self._consecutive_failures.get(device_id, 0)

        telemetry_stale = (
            failures >= MAX_CONSECUTIVE_FAILURES
            or telemetry is None
            or (
                telemetry.timestamp is not None
                and (now_utc - telemetry.timestamp).total_seconds() > STALE_TELEMETRY_SECONDS
            )
        )
        raw_state = SwervDeviceState(
            device=device,
            status=status,
            telemetry=telemetry,
            telemetry_stale=telemetry_stale,
        )

        pending = self._pending_commands.get(device_id)
        if pending is None:
            return raw_state

        cmd_mono, cmd_mode, cmd_speed = pending
        if now_mono - cmd_mono > PENDING_COMMAND_TTL_SECONDS:
            self._pending_commands.pop(device_id, None)
            return raw_state
        if raw_state.matches_command(cmd_mode, cmd_speed):
            self._pending_commands.pop(device_id, None)
            return raw_state
        return raw_state.with_command_overlay(cmd_mode, cmd_speed)

    def _build_snapshot(
        self,
        now_mono: float | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, SwervDeviceState]:
        mono = time.monotonic() if now_mono is None else now_mono
        utc = datetime.now(timezone.utc) if now_utc is None else now_utc
        return {
            device.golioth_device_id: self._build_device_state(device, mono, utc)
            for device in self._devices
        }

    async def _async_update_data(self) -> dict[str, SwervDeviceState]:
        now_mono = time.monotonic()
        try:
            if (
                self._last_device_list_refresh == 0.0
                or now_mono - self._last_device_list_refresh >= DEVICE_LIST_REFRESH_SECONDS
            ):
                self._devices = await self.client.async_get_devices()
                self._last_device_list_refresh = now_mono
                self._prune_removed_devices(
                    {device.golioth_device_id for device in self._devices}
                )

            if not self._devices:
                return {}

            if (
                self._last_status_refresh == 0.0
                or now_mono - self._last_status_refresh >= STATUS_REFRESH_SECONDS
            ):
                # Replace completely so absent devices do not keep stale online=True.
                self._raw_statuses = await self.client.async_get_devices_status()
                self._last_status_refresh = now_mono

            to_poll = [
                device
                for device in self._devices
                if now_mono >= self._telemetry_next_attempt_mono.get(device.golioth_device_id, 0.0)
            ]
            telemetry_results = await asyncio.gather(
                *(
                    self.client.async_get_telemetry(device.golioth_device_id)
                    for device in to_poll
                ),
                return_exceptions=True,
            )
        except SwervAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SwervError as err:
            raise UpdateFailed(str(err)) from err

        successes = 0
        last_error: BaseException | None = None

        for device, telemetry_result in zip(to_poll, telemetry_results, strict=True):
            device_id = device.golioth_device_id
            if isinstance(telemetry_result, SwervAuthError):
                raise ConfigEntryAuthFailed(str(telemetry_result)) from telemetry_result
            if isinstance(telemetry_result, BaseException):
                last_error = telemetry_result
                failures = self._consecutive_failures.get(device_id, 0) + 1
                self._consecutive_failures[device_id] = failures
                self._last_telemetry_errors[device_id] = str(telemetry_result)
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    self._raw_telemetry.pop(device_id, None)
                if failures >= 2:
                    backoff = min(
                        MAX_TELEMETRY_BACKOFF_SECONDS,
                        self._poll_interval_seconds * (2 ** (failures - 1)),
                    )
                    self._telemetry_next_attempt_mono[device_id] = now_mono + backoff
                if failures == 1:
                    _LOGGER.warning(
                        "Failed to fetch telemetry for SWERV device %s (attempt %d): %s",
                        device_id,
                        failures,
                        telemetry_result,
                    )
                else:
                    _LOGGER.debug(
                        "Failed to fetch telemetry for SWERV device %s (attempt %d): %s",
                        device_id,
                        failures,
                        telemetry_result,
                    )
            else:
                successes += 1
                prev_failures = self._consecutive_failures.get(device_id, 0)
                self._consecutive_failures[device_id] = 0
                self._last_telemetry_errors.pop(device_id, None)
                self._telemetry_next_attempt_mono.pop(device_id, None)
                self._raw_telemetry[device_id] = telemetry_result
                if prev_failures > 0:
                    _LOGGER.info(
                        "Telemetry recovered for SWERV device %s after %d failed attempts",
                        device_id,
                        prev_failures,
                    )

        has_status = any(
            device.golioth_device_id in self._raw_statuses for device in self._devices
        )
        if successes == 0 and last_error is not None and not has_status and not self._raw_telemetry:
            raise UpdateFailed(f"Failed to fetch SWERV telemetry: {last_error}") from last_error

        return self._build_snapshot(now_mono=time.monotonic(), now_utc=datetime.now(timezone.utc))

    async def async_command_device(
        self,
        golioth_device_id: str,
        resolver: Callable[[SwervDeviceState | None], tuple[int, int]],
    ) -> dict[str, Any]:
        """Serialize commands per device, resolve target state under lock, and overlay."""
        lock = self._get_device_lock(golioth_device_id)
        async with lock:
            current_state = (self.data or {}).get(golioth_device_id)
            mode, speed = resolver(current_state)
            clamped_speed = max(0, min(100, int(round(speed))))
            try:
                response = await self.client.async_set_device_state(
                    golioth_device_id, mode, clamped_speed
                )
            except SwervAuthError as err:
                if self.config_entry is not None:
                    self.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "SWERV Air authentication failed; please re-authenticate."
                ) from err
            except SwervError as err:
                raise HomeAssistantError(
                    f"Failed to update SWERV device: {err}"
                ) from err

            applied = response.get("applied") if isinstance(response, dict) else None
            applied_mode = mode
            applied_speed = clamped_speed
            if isinstance(applied, dict):
                maybe_mode = _valid_int_in(applied.get("mode"), set(MODE_INT_TO_PRESET))
                maybe_speed = _valid_int_in(applied.get("speed"))
                if maybe_mode is not None:
                    applied_mode = maybe_mode
                if maybe_speed is not None:
                    applied_speed = max(0, min(100, maybe_speed))

            now_mono = time.monotonic()
            self._telemetry_next_attempt_mono.pop(golioth_device_id, None)
            self._pending_commands[golioth_device_id] = (
                now_mono,
                applied_mode,
                applied_speed,
            )
            self.async_set_updated_data(
                self._build_snapshot(now_mono=now_mono, now_utc=datetime.now(timezone.utc))
            )
            self._schedule_delayed_refreshes(golioth_device_id)
            return response

    def _cancel_delayed_refreshes(self, golioth_device_id: str) -> None:
        for handle in self._delayed_refresh_tasks.pop(golioth_device_id, []):
            handle.cancel()

    def _schedule_delayed_refreshes(self, golioth_device_id: str) -> None:
        self._cancel_delayed_refreshes(golioth_device_id)
        handles: list[asyncio.TimerHandle] = []
        for delay in (POST_COMMAND_REFRESH_DELAY, POST_COMMAND_FINAL_REFRESH_DELAY):
            handles.append(
                self.hass.loop.call_later(delay, self._trigger_delayed_refresh)
            )
        self._delayed_refresh_tasks[golioth_device_id] = handles

    def _trigger_delayed_refresh(self) -> None:
        self.hass.async_create_task(self.async_request_refresh())

    async def async_shutdown(self) -> None:
        """Cancel any scheduled post-command refresh timers."""
        for device_id in list(self._delayed_refresh_tasks):
            self._cancel_delayed_refreshes(device_id)
        await super().async_shutdown()

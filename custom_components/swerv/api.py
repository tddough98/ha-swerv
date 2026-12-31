"""Async API client for the SWERV Air cloud backend (Supabase + Golioth)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import time
from typing import Any

import aiohttp

from .const import (
    MODE_AUTO,
    MODE_INT_TO_PRESET,
    REQUEST_TIMEOUT_SECONDS,
    SUPABASE_API_VERSION,
    SUPABASE_PUBLISHABLE_KEY,
    SUPABASE_URL,
    TOKEN_REFRESH_MARGIN_SECONDS,
)


class SwervError(Exception):
    """Base exception for SWERV Air API errors."""


class SwervAuthError(SwervError):
    """Authentication or authorization error."""


class SwervConnectionError(SwervError):
    """Network, timeout, or upstream server error."""


class SwervApiError(SwervError):
    """Unexpected API response or error status."""


def parse_iso_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not value or not isinstance(value, str):
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class SwervDeviceInfo:
    """Static metadata for a SWERV device on the account."""

    id: str
    golioth_device_id: str
    name: str
    home_id: str | None = None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> SwervDeviceInfo:
        golioth_id = str(payload["golioth_device_id"])
        return cls(
            id=str(payload.get("id") or golioth_id),
            golioth_device_id=golioth_id,
            name=str(payload.get("name") or "SWERV"),
            home_id=str(payload["home_id"]) if payload.get("home_id") else None,
        )


@dataclass(frozen=True)
class SwervDeviceStatus:
    """Online status and firmware versions from read-devices-status."""

    golioth_device_id: str
    online: bool
    last_seen_online: datetime | None = None
    last_seen_offline: datetime | None = None
    last_report: datetime | None = None
    versions: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> SwervDeviceStatus:
        raw_versions = payload.get("versions")
        versions: dict[str, str] = {}
        if isinstance(raw_versions, dict):
            versions = {str(k): str(v) for k, v in raw_versions.items() if v is not None}
        return cls(
            golioth_device_id=str(payload["golioth_device_id"]),
            online=bool(payload.get("online", False)),
            last_seen_online=parse_iso_timestamp(payload.get("last_seen_online")),
            last_seen_offline=parse_iso_timestamp(payload.get("last_seen_offline")),
            last_report=parse_iso_timestamp(payload.get("last_report")),
            versions=versions,
        )


@dataclass(frozen=True)
class SwervTelemetry:
    """Live telemetry snapshot from read-telemetry."""

    golioth_device_id: str
    timestamp: datetime | None
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> SwervTelemetry:
        raw_data = payload.get("data")
        return cls(
            golioth_device_id=str(payload["golioth_device_id"]),
            timestamp=parse_iso_timestamp(payload.get("time")),
            data=dict(raw_data) if isinstance(raw_data, dict) else {},
        )

    def with_override(self, mode: int, speed: int) -> SwervTelemetry:
        """Return a copy overlaying a pending desired mode/speed command."""
        updated = dict(self.data)
        updated["mode"] = mode
        if mode == MODE_AUTO:
            updated["speed_ceiling"] = speed
            if speed == 0:
                updated["speed"] = 0
        else:
            updated["speed"] = speed
            updated["speed_ceiling"] = speed
        return replace(self, data=updated)


@dataclass(frozen=True)
class SwervDeviceState:
    """Combined device metadata, connectivity status, and telemetry."""

    device: SwervDeviceInfo
    status: SwervDeviceStatus | None
    telemetry: SwervTelemetry | None

    @property
    def golioth_device_id(self) -> str:
        return self.device.golioth_device_id

    @property
    def data(self) -> dict[str, Any]:
        return self.telemetry.data if self.telemetry else {}

    @property
    def online(self) -> bool | None:
        if self.status is None:
            return None
        return self.status.online

    @property
    def firmware_version(self) -> str | None:
        if self.status is None:
            return None
        return self.status.versions.get("esp")

    @property
    def ui_firmware_version(self) -> str | None:
        if self.status is None:
            return None
        return self.status.versions.get("ui-tsd-fw")

    @property
    def mode(self) -> int | None:
        return _as_int(self.data.get("mode"))

    @property
    def preset_mode(self) -> str | None:
        mode = self.mode
        if mode is None:
            return None
        return MODE_INT_TO_PRESET.get(mode)

    @property
    def live_speed(self) -> int | None:
        return _as_int(self.data.get("speed"))

    @property
    def speed_ceiling(self) -> int | None:
        return _as_int(self.data.get("speed_ceiling"))

    @property
    def is_on(self) -> bool | None:
        if self.telemetry is None:
            return None
        mode = self.mode
        ceiling = self.speed_ceiling
        speed = self.live_speed
        if mode == MODE_AUTO and ceiling is not None:
            return ceiling > 0
        if speed is not None:
            return speed > 0
        if ceiling is not None:
            return ceiling > 0
        return None

    @property
    def target_percentage(self) -> int | None:
        if self.telemetry is None:
            return None
        is_on = self.is_on
        if is_on is None:
            return None
        if not is_on:
            return 0
        if self.mode == MODE_AUTO and self.speed_ceiling is not None:
            return max(0, min(100, self.speed_ceiling))
        if self.live_speed is not None:
            return max(0, min(100, self.live_speed))
        if self.speed_ceiling is not None:
            return max(0, min(100, self.speed_ceiling))
        return None

    def get_int(self, key: str) -> int | None:
        return _as_int(self.data.get(key))

    def get_float(self, key: str) -> float | None:
        return _as_float(self.data.get(key))

    def get_str(self, key: str) -> str | None:
        value = self.data.get(key)
        if value is None:
            return None
        return str(value)

    def with_pending_command(
        self,
        command_time: datetime,
        mode: int,
        speed: int,
        ttl_seconds: float,
        now: datetime | None = None,
    ) -> SwervDeviceState:
        """Overlay a pending command if telemetry is missing or predates it."""
        current = now or datetime.now(timezone.utc)
        if (current - command_time).total_seconds() > ttl_seconds:
            return self
        if self.telemetry is not None and self.telemetry.timestamp is not None:
            if self.telemetry.timestamp > command_time:
                return self
        base_telemetry = self.telemetry or SwervTelemetry(
            golioth_device_id=self.golioth_device_id,
            timestamp=None,
            data={},
        )
        return replace(self, telemetry=base_telemetry.with_override(mode, speed))


class SwervApiClient:
    """Async client for SWERV Air's Supabase REST and Edge Function API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        *,
        base_url: str = SUPABASE_URL,
        api_key: str = SUPABASE_PUBLISHABLE_KEY,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at: float = 0.0
        self._user_id: str | None = None
        self._auth_lock = asyncio.Lock()

    @property
    def user_id(self) -> str | None:
        """Return the authenticated Supabase user ID, if known."""
        return self._user_id

    def _base_headers(self) -> dict[str, str]:
        return {
            "apikey": self._api_key,
            "Accept": "*/*",
        }

    def _store_session(self, payload: dict[str, Any]) -> str:
        access_token = payload.get("access_token")
        if not access_token:
            raise SwervAuthError("Authentication response missing access_token")
        self._access_token = str(access_token)
        refresh_token = payload.get("refresh_token")
        if refresh_token:
            self._refresh_token = str(refresh_token)
        expires_at = payload.get("expires_at")
        expires_in = payload.get("expires_in")
        if isinstance(expires_at, (int, float)):
            self._expires_at = float(expires_at)
        elif isinstance(expires_in, (int, float)):
            self._expires_at = time.time() + float(expires_in)
        else:
            self._expires_at = time.time() + 3600.0
        user = payload.get("user")
        if isinstance(user, dict) and user.get("id"):
            self._user_id = str(user["id"])
        return self._access_token

    async def _async_token_request(
        self, grant_type: str, body: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self._base_url}/auth/v1/token?grant_type={grant_type}"
        headers = {
            **self._base_headers(),
            "Content-Type": "application/json;charset=UTF-8",
            "x-supabase-api-version": SUPABASE_API_VERSION,
        }
        try:
            async with self._session.post(
                url,
                headers=headers,
                json=body,
                timeout=self._timeout,
            ) as resp:
                status = resp.status
                try:
                    data = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError):
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                return status, data
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise SwervConnectionError(f"Failed to reach SWERV auth service: {err}") from err

    async def async_login(self) -> str:
        """Sign in with email and password and return the Supabase user ID."""
        async with self._auth_lock:
            status, data = await self._async_token_request(
                "password",
                {"email": self._email, "password": self._password},
            )
            if status in (400, 401, 403):
                message = data.get("error_description") or data.get("msg") or "Invalid credentials"
                raise SwervAuthError(str(message))
            if status >= 500:
                raise SwervConnectionError(f"SWERV auth service error ({status})")
            if status != 200:
                raise SwervApiError(f"Unexpected SWERV auth status ({status})")
            self._store_session(data)
            if not self._user_id:
                raise SwervAuthError("Authentication response missing user id")
            return self._user_id

    async def async_ensure_token(self, force_refresh: bool = False) -> str:
        """Return a valid access token, refreshing or re-logging in as needed."""
        now = time.time()
        if (
            not force_refresh
            and self._access_token is not None
            and now < self._expires_at - TOKEN_REFRESH_MARGIN_SECONDS
        ):
            return self._access_token

        async with self._auth_lock:
            now = time.time()
            if (
                not force_refresh
                and self._access_token is not None
                and now < self._expires_at - TOKEN_REFRESH_MARGIN_SECONDS
            ):
                return self._access_token

            if self._refresh_token:
                status, data = await self._async_token_request(
                    "refresh_token",
                    {"refresh_token": self._refresh_token},
                )
                if status == 200:
                    return self._store_session(data)
                if status >= 500:
                    raise SwervConnectionError(f"SWERV auth service error ({status})")
                # 400/401/403 means the refresh token expired or was rotated; fall back to login.
                self._refresh_token = None
                self._access_token = None

            status, data = await self._async_token_request(
                "password",
                {"email": self._email, "password": self._password},
            )
            if status in (400, 401, 403):
                message = data.get("error_description") or data.get("msg") or "Invalid credentials"
                raise SwervAuthError(str(message))
            if status >= 500:
                raise SwervConnectionError(f"SWERV auth service error ({status})")
            if status != 200:
                raise SwervApiError(f"Unexpected SWERV auth status ({status})")
            return self._store_session(data)

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        retry_auth: bool = True,
    ) -> Any:
        token = await self.async_ensure_token(force_refresh=False)
        headers = {
            **self._base_headers(),
            "Authorization": f"Bearer {token}",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)

        url = f"{self._base_url}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                json=json_body,
                timeout=self._timeout,
            ) as resp:
                if resp.status in (401, 403) and retry_auth:
                    await self.async_ensure_token(force_refresh=True)
                    return await self._async_request(
                        method,
                        path,
                        json_body=json_body,
                        extra_headers=extra_headers,
                        retry_auth=False,
                    )
                if resp.status in (401, 403):
                    raise SwervAuthError(f"Unauthorized request to {path} ({resp.status})")
                if resp.status >= 500:
                    raise SwervConnectionError(f"SWERV server error on {path} ({resp.status})")
                if resp.status >= 400:
                    raise SwervApiError(f"SWERV API error on {path} ({resp.status})")
                try:
                    return await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError) as err:
                    raise SwervApiError(f"Invalid JSON response from {path}") from err
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise SwervConnectionError(f"Failed to communicate with SWERV API: {err}") from err

    async def async_get_devices(self) -> list[SwervDeviceInfo]:
        """Fetch all SWERV devices associated with the authenticated account."""
        payload = await self._async_request(
            "GET",
            "/rest/v1/devices?select=id%2Cgolioth_device_id%2Chome_id%2Cname",
            extra_headers={"Accept-Profile": "public"},
        )
        if not isinstance(payload, list):
            raise SwervApiError("Unexpected devices payload format")
        return [
            SwervDeviceInfo.from_api(item)
            for item in payload
            if isinstance(item, dict) and item.get("golioth_device_id")
        ]

    async def async_get_devices_status(self) -> dict[str, SwervDeviceStatus]:
        """Fetch online status and firmware versions for all account devices."""
        payload = await self._async_request(
            "POST",
            "/functions/v1/read-devices-status",
            json_body={},
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("devices"), list):
            raise SwervApiError("Unexpected device status payload format")
        result: dict[str, SwervDeviceStatus] = {}
        for item in payload["devices"]:
            if isinstance(item, dict) and item.get("golioth_device_id"):
                status = SwervDeviceStatus.from_api(item)
                result[status.golioth_device_id] = status
        return result

    async def async_get_telemetry(self, golioth_device_id: str) -> SwervTelemetry:
        """Fetch the latest telemetry reading for a single SWERV device."""
        payload = await self._async_request(
            "POST",
            "/functions/v1/read-telemetry",
            json_body={"golioth_device_id": golioth_device_id},
        )
        if not isinstance(payload, dict):
            raise SwervApiError("Unexpected telemetry payload format")
        payload_with_id = {"golioth_device_id": golioth_device_id, **payload}
        return SwervTelemetry.from_api(payload_with_id)

    async def async_set_device_state(
        self, golioth_device_id: str, mode: int, speed: int
    ) -> dict[str, Any]:
        """Set operating mode and speed (0-100) for a SWERV device."""
        if mode not in MODE_INT_TO_PRESET:
            raise ValueError(f"Unsupported SWERV mode: {mode}")
        clamped_speed = max(0, min(100, int(round(speed))))
        payload = await self._async_request(
            "POST",
            "/functions/v1/set-device-state",
            json_body={
                "golioth_device_id": golioth_device_id,
                "mode": mode,
                "speed": clamped_speed,
            },
        )
        if not isinstance(payload, dict):
            return {"applied": {"mode": mode, "speed": clamped_speed}}
        return payload

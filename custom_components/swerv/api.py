"""Async API client for the SWERV Air cloud backend (Supabase + Golioth)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import json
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

_CREDENTIAL_ERROR_CODES = frozenset(
    {"invalid_credentials", "invalid_grant", "email_not_confirmed"}
)


class SwervError(Exception):
    """Base exception for SWERV Air API errors."""


class SwervAuthError(SwervError):
    """Rejected account credentials during password authentication."""


class SwervConnectionError(SwervError):
    """Network, timeout, rate limit, or upstream server error."""


class SwervApiError(SwervError):
    """Unexpected API response or non-credential error status."""


class SwervForbiddenError(SwervApiError):
    """Access denied (HTTP 403) on a data or command endpoint."""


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


def _is_credential_rejection(status: int, data: dict[str, Any]) -> bool:
    """Return True if a password-grant error indicates rejected credentials."""
    if status in (401, 403):
        return True
    if status != 400:
        return False
    code = str(data.get("error_code") or data.get("error") or "").lower()
    if code in _CREDENTIAL_ERROR_CODES:
        return True
    message = str(data.get("error_description") or data.get("msg") or "").lower()
    return "invalid login credentials" in message


async def _async_read_error_detail(resp: aiohttp.ClientResponse) -> str:
    """Read up to 512 bytes of an error response body and summarize safely."""
    try:
        raw = await resp.content.read(512)
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        for key in ("error", "message", "msg", "error_description"):
            value = parsed.get(key)
            if value:
                text = str(value)
                break
    collapsed = " ".join(text.split())
    if len(collapsed) > 160:
        return collapsed[:157] + "..."
    return collapsed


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
    telemetry_stale: bool = False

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

    def matches_command(self, mode: int, speed: int) -> bool:
        """Return True if raw telemetry reflects the requested mode and speed."""
        if self.telemetry is None or self.mode != mode:
            return False
        if mode == MODE_AUTO:
            if speed > 0:
                return self.speed_ceiling == speed
            return self.live_speed == 0 and self.speed_ceiling in (0, None)
        return self.live_speed == speed

    def with_command_overlay(self, mode: int, speed: int) -> SwervDeviceState:
        """Return a copy overlaying a pending desired command over telemetry."""
        base_telemetry = self.telemetry or SwervTelemetry(
            golioth_device_id=self.golioth_device_id,
            timestamp=None,
            data={},
        )
        return replace(
            self,
            telemetry=base_telemetry.with_override(mode, speed),
            telemetry_stale=self.telemetry_stale,
        )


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
        self._expires_at_mono: float = 0.0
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
            raise SwervApiError("Authentication response missing access_token")
        self._access_token = str(access_token)
        refresh_token = payload.get("refresh_token")
        if refresh_token:
            self._refresh_token = str(refresh_token)
        expires_in = payload.get("expires_in")
        expires_at = payload.get("expires_at")
        if isinstance(expires_in, (int, float)):
            ttl = max(0.0, float(expires_in))
        elif isinstance(expires_at, (int, float)):
            ttl = max(0.0, float(expires_at) - time.time())
        else:
            ttl = 3600.0
        self._expires_at_mono = time.monotonic() + ttl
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

    async def _async_password_login_locked(self) -> str:
        """Perform password grant login while holding _auth_lock."""
        status, data = await self._async_token_request(
            "password",
            {"email": self._email, "password": self._password},
        )
        if _is_credential_rejection(status, data):
            message = data.get("error_description") or data.get("msg") or "Invalid credentials"
            raise SwervAuthError(str(message))
        if status == 429 or status >= 500:
            raise SwervConnectionError(f"SWERV auth service unavailable ({status})")
        if status != 200:
            message = data.get("error_description") or data.get("msg") or f"status {status}"
            raise SwervApiError(f"Unexpected SWERV auth error: {message}")
        return self._store_session(data)

    async def async_login(self) -> str:
        """Sign in with email and password and return the Supabase user ID."""
        async with self._auth_lock:
            await self._async_password_login_locked()
            if not self._user_id:
                raise SwervApiError("Authentication response missing user id")
            return self._user_id

    async def async_ensure_token(self, failed_token: str | None = None) -> str:
        """Return a valid access token, refreshing or re-logging in as needed.

        Passing ``failed_token`` handles concurrent 401 responses: if another
        coroutine already replaced the token, the new token is returned without
        issuing another refresh call.
        """
        if (
            failed_token is None
            and self._access_token is not None
            and time.monotonic() < self._expires_at_mono - TOKEN_REFRESH_MARGIN_SECONDS
        ):
            return self._access_token

        async with self._auth_lock:
            if (
                failed_token is not None
                and self._access_token is not None
                and self._access_token != failed_token
            ):
                return self._access_token

            if (
                failed_token is None
                and self._access_token is not None
                and time.monotonic() < self._expires_at_mono - TOKEN_REFRESH_MARGIN_SECONDS
            ):
                return self._access_token

            if self._refresh_token:
                status, data = await self._async_token_request(
                    "refresh_token",
                    {"refresh_token": self._refresh_token},
                )
                if status == 200:
                    return self._store_session(data)
                if status == 429 or status >= 500:
                    # Keep the refresh token on transient/rate-limit errors.
                    raise SwervConnectionError(f"SWERV auth refresh unavailable ({status})")
                if status in (400, 401, 403):
                    # Refresh token expired or rotated; fall back to password login.
                    self._refresh_token = None
                    self._access_token = None
                else:
                    raise SwervApiError(f"Unexpected SWERV refresh status ({status})")

            return await self._async_password_login_locked()

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        retry_auth: bool = True,
    ) -> Any:
        token = await self.async_ensure_token()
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
                if resp.status == 401 and retry_auth:
                    await self.async_ensure_token(failed_token=token)
                    return await self._async_request(
                        method,
                        path,
                        json_body=json_body,
                        extra_headers=extra_headers,
                        retry_auth=False,
                    )
                if resp.status == 401:
                    detail = await _async_read_error_detail(resp)
                    suffix = f": {detail}" if detail else ""
                    raise SwervApiError(
                        f"Unauthorized request to {path} after token refresh (401){suffix}"
                    )
                if resp.status == 403:
                    detail = await _async_read_error_detail(resp)
                    suffix = f": {detail}" if detail else ""
                    raise SwervForbiddenError(f"Forbidden request to {path} (403){suffix}")
                if resp.status == 429 or resp.status >= 500:
                    detail = await _async_read_error_detail(resp)
                    suffix = f": {detail}" if detail else ""
                    raise SwervConnectionError(
                        f"SWERV server error on {path} ({resp.status}){suffix}"
                    )
                if resp.status >= 400:
                    detail = await _async_read_error_detail(resp)
                    suffix = f": {detail}" if detail else ""
                    raise SwervApiError(f"SWERV API error on {path} ({resp.status}){suffix}")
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

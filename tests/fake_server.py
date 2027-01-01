"""Shared in-process mock of the SWERV Air Supabase + Golioth backend."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from aiohttp import web

from custom_components.swerv.const import MODE_AUTO


def default_telemetry_data(
    device_id: str,
    *,
    mode: int = MODE_AUTO,
    speed: int = 35,
    speed_ceiling: int = 70,
    timestamp: str = "2026-12-31T02:08:31.639989+00:00",
) -> dict[str, Any]:
    """Return a representative telemetry payload for tests."""
    return {
        "golioth_device_id": device_id,
        "time": timestamp,
        "data": {
            "indoor_co2": 760,
            "indoor_co2_inst": 715,
            "indoor_rh": 40,
            "indoor_rh_inst": 42,
            "indoor_temp": 18.5,
            "mode": mode,
            "speed": speed,
            "speed_ceiling": speed_ceiling,
            "rpm1": 1800,
            "rpm3": 1800,
            "dir": "FWD,FWD,FWD,FWD",
            "thermistor_1": 8.5,
            "thermistor_2": 8.8,
            "thermistor_3": 18.0,
            "thermistor_4": 17.6,
            "co2_peak": 790,
            "co2_frc": -380,
        },
    }


class FakeSwervServer:
    """In-process aiohttp server mimicking SWERV Air's Supabase API."""

    def __init__(self) -> None:
        self.app = web.Application()
        self.app.router.add_post("/auth/v1/token", self.handle_token)
        self.app.router.add_get("/rest/v1/devices", self.handle_devices)
        self.app.router.add_post(
            "/functions/v1/read-devices-status", self.handle_status
        )
        self.app.router.add_post(
            "/functions/v1/read-telemetry", self.handle_telemetry
        )
        self.app.router.add_post(
            "/functions/v1/set-device-state", self.handle_set_state
        )

        self.password_logins = 0
        self.refresh_calls = 0
        self.status_calls = 0
        self.telemetry_calls = 0
        self.fail_password_status: int | None = None
        self.fail_password_body: dict[str, Any] | None = None
        self.malform_login_response = False
        self.fail_refresh_status: int | None = None
        self.force_edge_401_once = False
        self.force_edge_401_always = False
        self.force_edge_403 = False
        self.force_edge_429_once = False
        self.set_state_status: int | None = None
        self.set_state_delay = 0.0
        self.set_state_history: list[dict[str, Any]] = []
        self.applied_override: dict[str, Any] | None = None
        self.token_counter = 0

        self.devices: list[dict[str, Any]] = [
            {
                "id": "db-id-1",
                "golioth_device_id": "test-device-id",
                "home_id": "home-id-1",
                "name": "Bedroom SWERV",
            }
        ]
        self.statuses: list[dict[str, Any]] = [
            {
                "golioth_device_id": "test-device-id",
                "online": True,
                "last_seen_online": "2026-12-31T00:05:24.168Z",
                "last_seen_offline": None,
                "last_report": "2026-12-31T02:07:30.724Z",
                "versions": {
                    "esp": "0.21.0",
                    "ui-tsd-fw": "0.11.0",
                    "ui-tsd-assets": "11",
                },
            }
        ]
        self.telemetry_by_device: dict[str, dict[str, Any]] = {
            "test-device-id": default_telemetry_data("test-device-id")
        }
        self.telemetry_error_by_device: dict[str, int] = {}
        self.telemetry_error_body_by_device: dict[str, Any] = {}

        self.runner: web.AppRunner | None = None
        self.base_url = ""

    async def start(self) -> None:
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None  # noqa: SLF001
        port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        self.base_url = f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    def _issue_tokens(self) -> dict[str, Any]:
        self.token_counter += 1
        return {
            "access_token": f"access-{self.token_counter}",
            "refresh_token": f"refresh-{self.token_counter}",
            "token_type": "bearer",
            "expires_in": 3600,
            "expires_at": int(time.time()) + 3600,
            "user": {"id": "user-uuid-123", "email": "user@example.com"},
        }

    async def handle_token(self, request: web.Request) -> web.Response:
        assert request.headers.get("apikey") == "test-publishable-key"
        grant_type = request.query.get("grant_type")
        body = await request.json()

        if grant_type == "password":
            self.password_logins += 1
            if self.fail_password_status is not None:
                return web.json_response(
                    self.fail_password_body
                    or {"error_description": "Invalid login credentials"},
                    status=self.fail_password_status,
                )
            if (
                body.get("email") != "user@example.com"
                or body.get("password") != "secret"
            ):
                return web.json_response(
                    {
                        "error_code": "invalid_credentials",
                        "error_description": "Invalid login credentials",
                    },
                    status=400,
                )
            if self.malform_login_response:
                return web.json_response({"unexpected": True}, status=200)
            return web.json_response(self._issue_tokens())

        if grant_type == "refresh_token":
            self.refresh_calls += 1
            await asyncio.sleep(0.02)
            if self.fail_refresh_status is not None:
                return web.json_response(
                    {"error_description": "Refresh error"},
                    status=self.fail_refresh_status,
                )
            return web.json_response(self._issue_tokens())

        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    def _check_auth(self, request: web.Request) -> web.Response | None:
        if request.headers.get("apikey") != "test-publishable-key":
            return web.json_response({"error": "missing_apikey"}, status=401)
        if not request.headers.get("Authorization", "").startswith("Bearer access-"):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.force_edge_401_always:
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.force_edge_401_once:
            self.force_edge_401_once = False
            return web.json_response({"error": "expired"}, status=401)
        if self.force_edge_403:
            return web.json_response({"error": "forbidden"}, status=403)
        if self.force_edge_429_once:
            self.force_edge_429_once = False
            return web.json_response({"error": "rate_limited"}, status=429)
        return None

    async def handle_devices(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        assert request.headers.get("Accept-Profile") == "public"
        return web.json_response(self.devices)

    async def handle_status(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        self.status_calls += 1
        return web.json_response({"devices": self.statuses})

    async def handle_telemetry(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        self.telemetry_calls += 1
        body = await request.json()
        device_id = body["golioth_device_id"]
        if device_id in self.telemetry_error_by_device:
            err_body = self.telemetry_error_body_by_device.get(
                device_id, {"error": "device_error"}
            )
            if isinstance(err_body, str):
                return web.Response(text=err_body, status=self.telemetry_error_by_device[device_id])
            return web.json_response(
                err_body,
                status=self.telemetry_error_by_device[device_id],
            )
        payload = self.telemetry_by_device.get(device_id)
        if payload is None:
            return web.json_response({"error": "not_found"}, status=404)
        return web.json_response(payload)

    async def handle_set_state(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        if self.set_state_delay:
            await asyncio.sleep(self.set_state_delay)
        if self.set_state_status is not None:
            return web.json_response(
                {"error": "command_failed"}, status=self.set_state_status
            )
        body = await request.json()
        self.set_state_history.append(body)
        applied = self.applied_override or {
            "mode": body["mode"],
            "speed": body["speed"],
        }
        return web.json_response({"applied": applied})

"""Unit tests for SwervApiClient using an in-process aiohttp test server."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import aiohttp
from aiohttp import web
import pytest

from custom_components.swerv.api import (
    SwervApiClient,
    SwervApiError,
    SwervAuthError,
    SwervConnectionError,
)
from custom_components.swerv.const import MODE_AUTO, MODE_DUAL_ERV, MODE_ERV


class FakeSwervServer:
    """Minimal in-process mock of the SWERV Supabase backend."""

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
        self.fail_password_status: int | None = None
        self.fail_refresh_status: int | None = None
        self.force_edge_401_once = False
        self.last_set_state: dict[str, Any] | None = None
        self.seen_headers: list[dict[str, str]] = []
        self.token_counter = 0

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
                    {"error_description": "Invalid login credentials"},
                    status=self.fail_password_status,
                )
            if body.get("email") != "user@example.com" or body.get("password") != "secret":
                return web.json_response(
                    {"error_description": "Invalid login credentials"}, status=400
                )
            return web.json_response(self._issue_tokens())

        if grant_type == "refresh_token":
            self.refresh_calls += 1
            await asyncio.sleep(0.02)
            if self.fail_refresh_status is not None:
                return web.json_response(
                    {"error_description": "Refresh token expired"},
                    status=self.fail_refresh_status,
                )
            return web.json_response(self._issue_tokens())

        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    def _check_auth(self, request: web.Request) -> web.Response | None:
        self.seen_headers.append(dict(request.headers))
        if request.headers.get("apikey") != "test-publishable-key":
            return web.json_response({"error": "missing_apikey"}, status=401)
        if not request.headers.get("Authorization", "").startswith("Bearer access-"):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.force_edge_401_once:
            self.force_edge_401_once = False
            return web.json_response({"error": "expired"}, status=401)
        return None

    async def handle_devices(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        assert request.headers.get("Accept-Profile") == "public"
        return web.json_response(
            [
                {
                    "id": "db-id-1",
                    "golioth_device_id": "test-device-id",
                    "home_id": "home-id-1",
                    "name": "Bedroom SWERV",
                }
            ]
        )

    async def handle_status(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        return web.json_response(
            {
                "devices": [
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
            }
        )

    async def handle_telemetry(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        body = await request.json()
        assert body["golioth_device_id"] == "test-device-id"
        return web.json_response(
            {
                "golioth_device_id": "test-device-id",
                "time": "2026-12-31T02:08:31.639989+00:00",
                "data": {
                    "indoor_co2": 760,
                    "indoor_co2_inst": 715,
                    "indoor_rh": 40,
                    "indoor_rh_inst": 42,
                    "indoor_temp": 18.5,
                    "mode": MODE_AUTO,
                    "speed": 35,
                    "speed_ceiling": 70,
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
        )

    async def handle_set_state(self, request: web.Request) -> web.Response:
        if (err := self._check_auth(request)) is not None:
            return err
        body = await request.json()
        self.last_set_state = body
        return web.json_response(
            {"applied": {"mode": body["mode"], "speed": body["speed"]}}
        )


@pytest.fixture
async def server() -> FakeSwervServer:
    srv = FakeSwervServer()
    await srv.start()
    try:
        yield srv
    finally:
        await srv.stop()


async def test_login_success_and_device_endpoints(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        user_id = await client.async_login()
        assert user_id == "user-uuid-123"
        assert client.user_id == "user-uuid-123"

        devices = await client.async_get_devices()
        assert len(devices) == 1
        assert devices[0].golioth_device_id == "test-device-id"
        assert devices[0].name == "Bedroom SWERV"

        statuses = await client.async_get_devices_status()
        status = statuses["test-device-id"]
        assert status.online is True
        assert status.versions["esp"] == "0.21.0"
        assert status.versions["ui-tsd-fw"] == "0.11.0"

        telemetry = await client.async_get_telemetry("test-device-id")
        assert telemetry.data["indoor_co2"] == 760
        assert telemetry.data["mode"] == MODE_AUTO
        assert telemetry.timestamp is not None

        res = await client.async_set_device_state("test-device-id", MODE_DUAL_ERV, 150)
        assert res == {"applied": {"mode": MODE_DUAL_ERV, "speed": 100}}
        assert server.last_set_state == {
            "golioth_device_id": "test-device-id",
            "mode": MODE_DUAL_ERV,
            "speed": 100,
        }

        res_low = await client.async_set_device_state("test-device-id", MODE_ERV, -10)
        assert res_low == {"applied": {"mode": MODE_ERV, "speed": 0}}


async def test_login_error_mapping(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        server.fail_password_status = 400
        client = SwervApiClient(
            session,
            "user@example.com",
            "bad",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        with pytest.raises(SwervAuthError):
            await client.async_login()

        server.fail_password_status = 502
        with pytest.raises(SwervConnectionError):
            await client.async_login()

        server.fail_password_status = 418
        with pytest.raises(SwervApiError):
            await client.async_login()


async def test_concurrent_refresh_runs_once(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        await client.async_login()
        # Force token near expiry so refresh is triggered.
        client._expires_at = time.time() + 10  # noqa: SLF001

        tokens = await asyncio.gather(
            client.async_ensure_token(),
            client.async_ensure_token(),
            client.async_ensure_token(),
        )
        assert tokens == ["access-2", "access-2", "access-2"]
        assert server.refresh_calls == 1
        assert server.password_logins == 1


async def test_refresh_failure_falls_back_to_password_login(
    server: FakeSwervServer,
) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        await client.async_login()
        client._expires_at = time.time() - 5  # noqa: SLF001
        server.fail_refresh_status = 400

        token = await client.async_ensure_token()
        assert token == "access-2"
        assert server.refresh_calls == 1
        assert server.password_logins == 2


async def test_request_retries_once_on_401(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        await client.async_login()
        server.force_edge_401_once = True

        statuses = await client.async_get_devices_status()
        assert statuses["test-device-id"].online is True
        assert server.refresh_calls == 1


async def test_set_device_state_rejects_invalid_mode(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        with pytest.raises(ValueError, match="Unsupported SWERV mode"):
            await client.async_set_device_state("test-device-id", 99, 50)

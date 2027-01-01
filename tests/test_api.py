"""Unit tests for SwervApiClient using an in-process aiohttp test server."""

from __future__ import annotations

import asyncio
import time

import aiohttp
import pytest

from custom_components.swerv.api import (
    SwervApiClient,
    SwervApiError,
    SwervAuthError,
    SwervConnectionError,
    SwervForbiddenError,
)
from custom_components.swerv.const import MODE_AUTO, MODE_DUAL_ERV, MODE_ERV
from tests.fake_server import FakeSwervServer


@pytest.fixture
async def server(socket_enabled) -> FakeSwervServer:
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
        assert server.set_state_history[-1] == {
            "golioth_device_id": "test-device-id",
            "mode": MODE_DUAL_ERV,
            "speed": 100,
        }

        res_low = await client.async_set_device_state("test-device-id", MODE_ERV, -10)
        assert res_low == {"applied": {"mode": MODE_ERV, "speed": 0}}


async def test_login_error_mapping(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "bad",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        server.fail_password_status = 400
        server.fail_password_body = {
            "error_code": "invalid_credentials",
            "error_description": "Invalid login credentials",
        }
        with pytest.raises(SwervAuthError):
            await client.async_login()

        # Non-credential 400 error should NOT trigger reauth.
        server.fail_password_status = 400
        server.fail_password_body = {
            "error_code": "validation_failed",
            "error_description": "Malformed request",
        }
        with pytest.raises(SwervApiError):
            await client.async_login()

        server.fail_password_status = 429
        server.fail_password_body = {"error_description": "Too many requests"}
        with pytest.raises(SwervConnectionError):
            await client.async_login()

        server.fail_password_status = 502
        with pytest.raises(SwervConnectionError):
            await client.async_login()

        server.fail_password_status = 418
        with pytest.raises(SwervApiError):
            await client.async_login()


async def test_malformed_login_response_raises_api_error(
    server: FakeSwervServer,
) -> None:
    async with aiohttp.ClientSession() as session:
        server.malform_login_response = True
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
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
        client._expires_at_mono = time.monotonic() + 10  # noqa: SLF001

        tokens = await asyncio.gather(
            client.async_ensure_token(),
            client.async_ensure_token(),
            client.async_ensure_token(),
        )
        assert tokens == ["access-2", "access-2", "access-2"]
        assert server.refresh_calls == 1
        assert server.password_logins == 1


async def test_parallel_401_triggers_single_refresh(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        await client.async_login()
        stale_token = client._access_token  # noqa: SLF001

        tokens = await asyncio.gather(
            client.async_ensure_token(failed_token=stale_token),
            client.async_ensure_token(failed_token=stale_token),
            client.async_ensure_token(failed_token=stale_token),
        )
        assert tokens == ["access-2", "access-2", "access-2"]
        assert server.refresh_calls == 1


async def test_refresh_429_preserves_refresh_token(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        await client.async_login()
        client._expires_at_mono = time.monotonic() - 5  # noqa: SLF001
        server.fail_refresh_status = 429

        with pytest.raises(SwervConnectionError):
            await client.async_ensure_token()

        # Refresh token preserved and no fallback password login occurred.
        assert client._refresh_token == "refresh-1"  # noqa: SLF001
        assert server.password_logins == 1
        assert server.refresh_calls == 1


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
        client._expires_at_mono = time.monotonic() - 5  # noqa: SLF001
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


async def test_data_endpoint_403_and_persistent_401_do_not_raise_auth_error(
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

        server.force_edge_403 = True
        with pytest.raises(SwervForbiddenError):
            await client.async_get_telemetry("test-device-id")
        assert server.refresh_calls == 0

        server.force_edge_403 = False
        server.force_edge_401_always = True
        with pytest.raises(SwervApiError):
            await client.async_get_telemetry("test-device-id")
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


async def test_error_detail_extracted_from_502_body(server: FakeSwervServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SwervApiClient(
            session,
            "user@example.com",
            "secret",
            base_url=server.base_url,
            api_key="test-publishable-key",
        )
        await client.async_login()

        server.telemetry_error_by_device["test-device-id"] = 502
        server.telemetry_error_body_by_device["test-device-id"] = {
            "error": "upstream golioth timeout"
        }
        with pytest.raises(SwervConnectionError, match=r"502.*upstream golioth timeout"):
            await client.async_get_telemetry("test-device-id")

        long_text = "Bad gateway\n   from edge   " + ("x" * 300)
        server.telemetry_error_body_by_device["test-device-id"] = long_text
        with pytest.raises(SwervConnectionError) as exc_info:
            await client.async_get_telemetry("test-device-id")
        msg = str(exc_info.value)
        assert "(502): Bad gateway from edge " in msg
        assert msg.endswith("...")
        assert len(msg.split(": ", 1)[1]) <= 160

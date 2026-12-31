"""Pytest configuration for SWERV Air integration tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading custom_components/swerv in Home Assistant."""
    yield

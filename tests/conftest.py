"""Pytest configuration allowing standalone imports of api.py and const.py."""

from __future__ import annotations

from pathlib import Path
import sys
import types

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = REPO_ROOT / "custom_components" / "swerv"

# Register lightweight namespace packages so importing custom_components.swerv.api
# does not trigger custom_components/swerv/__init__.py (which requires homeassistant).
if "custom_components" not in sys.modules:
    cc_pkg = types.ModuleType("custom_components")
    cc_pkg.__path__ = [str(REPO_ROOT / "custom_components")]
    sys.modules["custom_components"] = cc_pkg

if "custom_components.swerv" not in sys.modules:
    swerv_pkg = types.ModuleType("custom_components.swerv")
    swerv_pkg.__path__ = [str(PKG_DIR)]
    sys.modules["custom_components.swerv"] = swerv_pkg

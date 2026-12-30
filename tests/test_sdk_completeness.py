"""Regression and contract tests for hachi.sdk exports and semver checks."""

from __future__ import annotations

import pytest


def test_sdk_exports_tool_authoring_errors_and_gateway_client() -> None:
    """hachi.sdk exposes BootDeps, ToolRegistrar, HachiError, and typed gateway client types."""
    import hachi.sdk as sdk

    expected = [
        "BootDeps",
        "ToolRegistrar",
        "ToolRegistry",
        "ToolSpec",
        "HachiError",
        "SDKVersionError",
        "GatewayClient",
        "GatewayError",
        "RuntimeEvent",
        "StreamQuery",
        "stream_events",
    ]
    for name in expected:
        assert hasattr(sdk, name), f"Missing export hachi.sdk.{name}"
        assert name in sdk.__all__, f"{name!r} missing from hachi.sdk.__all__"


def test_is_compatible_rejects_mismatched_major_version() -> None:
    """A newer major SDK version is not compatible with an older major requirement."""
    from hachi.sdk import is_compatible

    assert not is_compatible("1.0.0", current_sdk_version="2.0.0")
    assert not is_compatible("0.1.0", current_sdk_version="1.0.0")
    assert is_compatible("1.2.0", current_sdk_version="1.5.0")
    assert is_compatible("1.2.3", current_sdk_version="1.2.3")
    assert not is_compatible("1.2.4", current_sdk_version="1.2.3")


@pytest.mark.parametrize("bad_version", ["", "1", "abc", "-1.0.0", "1.2.3.4", "1.2.0-beta"])
def test_is_compatible_rejects_malformed_version_strings(bad_version: str) -> None:
    """Malformed semver strings raise SDKVersionError (a HachiError subclass)."""
    from hachi.sdk import HachiError, SDKVersionError, is_compatible

    assert issubclass(SDKVersionError, HachiError)
    with pytest.raises(SDKVersionError):
        is_compatible(bad_version)


def test_sdk_version_bumped_for_additive_exports() -> None:
    """Additive exports bump SDK_VERSION while remaining compatible with 0.1.0 packs."""
    from hachi.sdk import SDK_VERSION, is_compatible

    assert SDK_VERSION == "0.2.0"
    assert is_compatible("0.1.0")
    assert is_compatible("0.2.0")
    assert not is_compatible("0.3.0")

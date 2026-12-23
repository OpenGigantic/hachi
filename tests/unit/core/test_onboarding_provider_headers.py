"""Tests for the ``provider.headers`` answer of ``OnboardingService.apply_setup``."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.config import OnboardingService, get_hachi_paths, load_effective_config


@pytest.fixture
def service(isolated_hachi_home: Path) -> OnboardingService:
    return OnboardingService(paths=get_hachi_paths())


def _apply(service: OnboardingService, provider: dict[str, object]) -> None:
    service.apply_setup(service.build_tier_plan("lightning", {"provider": provider}))


def test_headers_answer_replaces_the_saved_headers(service: OnboardingService) -> None:
    _apply(service, {"kind": "openai-compatible", "headers": {"X-Tenant": "a"}})
    _apply(service, {"headers": {"X-Other": "b"}})

    assert load_effective_config().provider.headers == {"X-Other": "b"}


def test_empty_headers_answer_clears_the_saved_headers(service: OnboardingService) -> None:
    _apply(service, {"kind": "openai-compatible", "headers": {"X-Tenant": "a"}})
    _apply(service, {"headers": {}})

    assert load_effective_config().provider.headers == {}


def test_missing_headers_answer_leaves_the_saved_headers_alone(
    service: OnboardingService,
) -> None:
    _apply(service, {"kind": "openai-compatible", "headers": {"X-Tenant": "a"}})
    _apply(service, {"model": "other-model"})

    assert load_effective_config().provider.headers == {"X-Tenant": "a"}


def test_headers_answer_must_be_a_mapping(service: OnboardingService) -> None:
    with pytest.raises(ValueError, match="provider.headers"):
        _apply(service, {"headers": ["X-Tenant: a"]})

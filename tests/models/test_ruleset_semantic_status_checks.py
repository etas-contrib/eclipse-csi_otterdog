#  *******************************************************************************
#  Copyright (c) 2026 Eclipse Foundation and others.
#  This program and the accompanying materials are made available
#  under the terms of the Eclipse Public License 2.0
#  SPDX-License-Identifier: EPL-2.0
#  *******************************************************************************

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from otterdog.models.ruleset import StatusCheckSettings


APPS = {"vendor-ci": 81724, "code-audit": 4621, "another-app": 9473}


def settings(*checks: str) -> StatusCheckSettings:
    return StatusCheckSettings(do_not_enforce_on_create=False, strict=True, status_checks=list(checks))


def provider():
    async def lookup(slugs):
        return {slug: APPS[slug] for slug in slugs}
    return SimpleNamespace(get_app_ids=AsyncMock(side_effect=lookup))


@pytest.mark.parametrize("app_slug,app_id", [("vendor-ci", 81724), ("code-audit", 4621), ("another-app", 9473)])
async def test_arbitrary_app_slug_equals_numeric_integration_id(app_slug, app_id):
    github = provider()
    configured = settings(f"{app_slug}:build:linux")
    fetched = settings(f"{app_id}:build:linux")
    await configured.normalize_app_ids_for_comparison(github)
    await fetched.normalize_app_ids_for_comparison(github)
    assert configured.get_difference_from(fetched) is None
    assert fetched.get_difference_from(configured) is None


async def test_multiple_apps_and_order_are_semantically_equal():
    github = provider()
    configured = settings("vendor-ci:build", "code-audit:security")
    fetched = settings("4621:security", "81724:build")
    await configured.normalize_app_ids_for_comparison(github)
    await fetched.normalize_app_ids_for_comparison(github)
    assert configured.get_difference_from(fetched) is None


async def test_any_is_distinct_from_app_binding():
    github = provider()
    any_check = settings("any:build")
    no_prefix = settings("build")
    bound = settings("vendor-ci:build")
    for value in (any_check, no_prefix, bound):
        await value.normalize_app_ids_for_comparison(github)
    assert any_check.get_difference_from(no_prefix) is None
    assert any_check.get_difference_from(bound) is not None


async def test_unknown_or_different_app_ids_remain_distinct():
    github = provider()
    left = settings("vendor-ci:build")
    other = settings("99999:build")
    different_context = settings("81724:test")
    for value in (left, other, different_context):
        await value.normalize_app_ids_for_comparison(github)
    assert left.get_difference_from(other) is not None
    assert left.get_difference_from(different_context) is not None


async def test_numeric_only_comparison_requires_no_app_lookup():
    github = provider()
    left = settings("00081724:build")
    right = settings("81724:build")
    await left.normalize_app_ids_for_comparison(github)
    await right.normalize_app_ids_for_comparison(github)
    assert left.get_difference_from(right) is None
    github.get_app_ids.assert_not_awaited()


async def test_normalization_changes_only_in_memory_comparison_values():
    github = provider()
    original = "vendor-ci:build"
    value = settings(original)
    await value.normalize_app_ids_for_comparison(github)
    assert value.status_checks == ["81724:build"]
    assert original == "vendor-ci:build"

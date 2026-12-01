#  *******************************************************************************
#  Copyright (c) 2026 Eclipse Foundation and others.
#  This program and the accompanying materials are made available
#  under the terms of the Eclipse Public License 2.0
#  which is available at http://www.eclipse.org/legal/epl-v20.html
#  SPDX-License-Identifier: EPL-2.0
#  *******************************************************************************

import asyncio
from unittest.mock import AsyncMock

import pytest
from pretend import stub

from otterdog.providers.github.exception import GitHubException
from otterdog.providers.github.rest.app_client import AppClient


@pytest.mark.parametrize("app_id,slug", [(15368, "github-actions"), (2740, "renovate"), (254, "codecov")])
@pytest.mark.parametrize("numeric_first", [False, True])
async def test_app_lookup_both_directions(app_id, slug, numeric_first):
    request = AsyncMock(return_value={"id": app_id, "slug": slug, "node_id": "opaque-node-id"})
    client = AppClient(stub(requester=stub(request_json=request)))

    if numeric_first:
        assert await client.get_app_slug(app_id) == slug
    else:
        assert await client.get_app_ids(slug) == (app_id, "opaque-node-id")
    assert await client.get_app_slug(app_id) == slug
    assert await client.get_app_ids(slug) == (app_id, "opaque-node-id")
    assert await client.get_app_ids(str(app_id)) == (app_id, "opaque-node-id")
    request.assert_awaited_once_with("GET", f"/app/{app_id}" if numeric_first else f"/apps/{slug}")


async def test_installed_apps_are_reused_without_request():
    request = AsyncMock()
    client = AppClient(stub(requester=stub(request_json=request)))
    client.remember_app_slugs({"42": "installed-app"})
    assert await client.get_app_slug(42) == "installed-app"
    request.assert_not_awaited()


async def test_concurrent_missing_app_lookup_is_cached():
    request = AsyncMock(side_effect=GitHubException(None, 404, "Not Found"))
    client = AppClient(stub(requester=stub(request_json=request)))
    assert await asyncio.gather(*(client.get_app_slug(999999999) for _ in range(5))) == [None] * 5
    assert await client.get_app_slug(999999999) is None
    request.assert_awaited_once_with("GET", "/app/999999999")


@pytest.mark.parametrize("status", [403, 429, 500])
async def test_other_errors_are_not_cached_as_missing(status):
    request = AsyncMock(side_effect=GitHubException(None, status, "error"))
    client = AppClient(stub(requester=stub(request_json=request)))
    for _ in range(2):
        with pytest.raises(RuntimeError, match=f"status={status}"):
            await client.get_app_slug(42)
    assert request.await_count == 2

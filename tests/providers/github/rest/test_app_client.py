#  *******************************************************************************
#  Copyright (c) 2026 Eclipse Foundation and others.
#  This program and the accompanying materials are made available
#  under the terms of the Eclipse Public License 2.0
#  which is available at http://www.eclipse.org/legal/epl-v20.html
#  SPDX-License-Identifier: EPL-2.0
#  *******************************************************************************

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from otterdog.providers.github.exception import GitHubException
from otterdog.providers.github.rest.app_client import AppClient


@pytest.mark.parametrize("app_id,slug", [(15368, "github-actions"), (2740, "renovate"), (254, "codecov")])
@pytest.mark.parametrize("numeric_first", [True, False])
async def test_app_lookup_bidirectional_cache(app_id, slug, numeric_first):
    request = AsyncMock(return_value={"id": app_id, "slug": slug, "node_id": "node"})
    client = AppClient(SimpleNamespace(requester=SimpleNamespace(request_json=request)))
    if numeric_first:
        assert await client.get_app_slug(app_id) == slug
    else:
        assert await client.get_app_ids(slug) == (app_id, "node")
    assert await client.get_app_slug(app_id) == slug
    assert await client.get_app_ids(slug) == (app_id, "node")
    assert await client.get_app_ids(str(app_id)) == (app_id, "node")
    request.assert_awaited_once_with("GET", f"/app/{app_id}" if numeric_first else f"/apps/{slug}")


async def test_app_lookup_concurrent():
    async def respond(*args):
        await asyncio.sleep(0)
        return {"id": 2740, "slug": "renovate", "node_id": "node"}

    request = AsyncMock(side_effect=respond)
    client = AppClient(SimpleNamespace(requester=SimpleNamespace(request_json=request)))
    assert await asyncio.gather(*(client.get_app_slug(2740) for _ in range(10))) == ["renovate"] * 10
    request.assert_awaited_once_with("GET", "/app/2740")


async def test_missing_app_is_cached():
    request = AsyncMock(side_effect=GitHubException(None, 404, "Not Found"))
    client = AppClient(SimpleNamespace(requester=SimpleNamespace(request_json=request)))
    assert await client.get_app_slug(999999999) is None
    assert await client.get_app_slug(999999999) is None
    request.assert_awaited_once_with("GET", "/app/999999999")
    with pytest.raises(RuntimeError):
        await client.get_app_ids("999999999")
    with pytest.raises(RuntimeError):
        await client.get_app_ids("missing-slug")


@pytest.mark.parametrize("status", [403, 429, 500])
async def test_app_lookup_propagates_other_errors(status):
    request = AsyncMock(side_effect=GitHubException(None, status, "error"))
    client = AppClient(SimpleNamespace(requester=SimpleNamespace(request_json=request)))
    for _ in range(2):
        with pytest.raises(RuntimeError, match=f"status={status}"):
            await client.get_app_slug(2740)
    assert request.await_count == 2

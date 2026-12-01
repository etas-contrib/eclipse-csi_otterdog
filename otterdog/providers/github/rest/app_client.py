#  *******************************************************************************
#  Copyright (c) 2023-2024 Eclipse Foundation and others.
#  This program and the accompanying materials are made available
#  under the terms of the Eclipse Public License 2.0
#  which is available at http://www.eclipse.org/legal/epl-v20.html
#  SPDX-License-Identifier: EPL-2.0
#  *******************************************************************************

import asyncio
from datetime import datetime
from typing import Any

from otterdog.logging import get_logger
from otterdog.providers.github.exception import GitHubException

from . import RestApi, RestClient, parse_iso_date_string

_logger = get_logger(__name__)


class AppClient(RestClient):
    def __init__(self, rest_api: RestApi):
        super().__init__(rest_api)
        self._apps: dict[str, dict[str, Any]] = {}
        self._app_slugs: dict[int, str | None] = {}
        self._app_lock = asyncio.Lock()

    def remember_app_slugs(self, app_slugs: dict[str, str]) -> None:
        """Reuse the ID-to-slug mapping returned by organization installations."""
        self._app_slugs.update({int(app_id): slug for app_id, slug in app_slugs.items() if slug})

    async def get_authenticated_app(self) -> dict[str, Any]:
        _logger.debug("retrieving authenticated app")

        try:
            return await self.requester.request_json("GET", "/app")
        except GitHubException as ex:
            raise RuntimeError(f"failed retrieving authenticated app:\n{ex}") from ex

    async def get_app_installations(self) -> list[dict[str, Any]]:
        _logger.debug("retrieving app installations")

        try:
            return await self.requester.request_paged_json("GET", "/app/installations")
        except GitHubException as ex:
            raise RuntimeError(f"failed retrieving app installations:\n{ex}") from ex

    async def get_app_installation(self, installation_id: int) -> dict[str, Any]:
        _logger.debug("retrieving app installation for id '%d'", installation_id)

        try:
            return await self.requester.request_json("GET", f"/app/installations/{installation_id}")
        except GitHubException as ex:
            raise RuntimeError(f"failed retrieving app installation:\n{ex}") from ex

    async def create_installation_access_token(self, installation_id: str) -> tuple[str, datetime]:
        _logger.debug("creating an installation access token for installation '%s'", installation_id)

        try:
            response = await self.requester.request_json("POST", f"/app/installations/{installation_id}/access_tokens")
            return response["token"], parse_iso_date_string(response["expires_at"])
        except GitHubException as ex:
            raise RuntimeError(f"failed creating installation access token:\n{ex}") from ex

    async def _get_app(self, identifier: str) -> dict[str, Any] | None:
        numeric = identifier.isascii() and identifier.isdecimal()
        if numeric:
            identifier = str(int(identifier))

        async with self._app_lock:
            if identifier not in self._apps:
                if numeric and int(identifier) in self._app_slugs and self._app_slugs[int(identifier)] is None:
                    return None
                # Unlike /apps/{slug}, /app/{id} is not publicly documented.
                path = f"/app/{identifier}" if numeric else f"/apps/{identifier}"
                try:
                    response = await self.requester.request_json("GET", path)
                except GitHubException as ex:
                    if not numeric or ex.status != 404:
                        raise
                    self._app_slugs[int(identifier)] = None
                    _logger.warning("app id %s could not be resolved; retaining numeric integration id", identifier)
                    return None
                self._apps[identifier] = response
                self._apps[str(response["id"])] = response
                self._apps[response["slug"]] = response
                self._app_slugs[response["id"]] = response["slug"]
            return self._apps[identifier]

    async def get_app_slug(self, app_id: int) -> str | None:
        if app_id in self._app_slugs:
            return self._app_slugs[app_id]

        try:
            response = await self._get_app(str(app_id))
            return response["slug"] if response is not None else None
        except GitHubException as ex:
            raise RuntimeError(f"failed retrieving app slug for id {app_id}:\n{ex}") from ex

    async def get_app_ids(self, app_slug: str) -> tuple[int, str]:
        _logger.debug("retrieving app node id")

        try:
            response = await self._get_app(app_slug)
            if response is None:
                raise RuntimeError(f"failed retrieving app node id: app '{app_slug}' not found")
            return response["id"], response["node_id"]
        except GitHubException as ex:
            raise RuntimeError(f"failed retrieving app node id:\n{ex}") from ex

"""Asynchronous Python client for TRMNL."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import Any, Self

from aiohttp import ClientResponse, ClientSession
from aiohttp.hdrs import METH_DELETE, METH_GET, METH_PATCH, METH_POST, METH_PUT
from yarl import URL

from trmnl.exceptions import (
    TRMNLAuthenticationError,
    TRMNLError,
    TRMNLForbiddenError,
    TRMNLNotFoundError,
    TRMNLRateLimitError,
)
from trmnl.models import (
    Device,
    DeviceResponse,
    DevicesResponse,
    OAuthToken,
    PlaylistItem,
    PlaylistItemsResponse,
    PluginSetting,
    PluginSettingResponse,
    PluginSettingsResponse,
    User,
    UserResponse,
)

VERSION = "1"

_LOGGER = logging.getLogger(__package__)

HOST = "trmnl.com"

_ERRORS: dict[int, type[TRMNLError]] = {
    403: TRMNLForbiddenError,
    404: TRMNLNotFoundError,
}


async def _error_message(response: ClientResponse) -> str:
    """Return the error message, with the server's reason when it sends one."""
    try:
        body = await response.json(content_type=None)
    except ValueError:
        body = None
    reason = body.get("error") if isinstance(body, dict) else None
    if isinstance(reason, str):
        return f"Request failed with status {response.status}: {reason}"
    return f"Request failed with status {response.status}."


@dataclass
class TRMNLClient:
    """Main class for handling connections with the TRMNL API."""

    token: str
    session: ClientSession | None = None
    request_timeout: int = 10
    # BYOS servers often use plain HTTP and a custom port.
    base_url: str = f"https://{HOST}"
    _close_session: bool = False

    async def _request(
        self,
        uri: str,
        *,
        method: str = METH_GET,
        data: dict[str, Any] | None = None,
    ) -> str:
        """Handle a request to the TRMNL API."""
        url = URL(self.base_url).joinpath(f"api/{uri}")
        headers = {
            "User-Agent": f"python-trmnl/{VERSION}",
            "Authorization": f"Bearer {self.token}",
            # Without it, Laravel BYOS servers redirect to a login page instead of 401.
            "Accept": "application/json",
        }

        if self.session is None:
            self.session = ClientSession()
            self._close_session = True

        async with asyncio.timeout(self.request_timeout):
            response = await self.session.request(
                method,
                url,
                headers=headers,
                json=data,
            )

        if response.status == 401:
            msg = "Authentication failed. Check your API token."
            raise TRMNLAuthenticationError(msg)

        if response.status == 429:
            retry_after = response.headers.get("Retry-After", "")
            raise TRMNLRateLimitError(
                await _error_message(response),
                int(retry_after) if retry_after.isdigit() else None,
            )

        if response.status >= 400:
            raise _ERRORS.get(response.status, TRMNLError)(
                await _error_message(response)
            )

        return await response.text()

    async def _get(self, uri: str) -> str:
        """Handle a GET request to the TRMNL API."""
        return await self._request(uri, method=METH_GET)

    async def _patch(self, uri: str, data: dict[str, Any]) -> str:
        """Handle a PATCH request to the TRMNL API."""
        return await self._request(uri, method=METH_PATCH, data=data)

    async def _post(self, uri: str, data: dict[str, Any]) -> str:
        """Handle a POST request to the TRMNL API."""
        return await self._request(uri, method=METH_POST, data=data)

    async def _put(self, uri: str, data: dict[str, Any]) -> str:
        """Handle a PUT request to the TRMNL API."""
        return await self._request(uri, method=METH_PUT, data=data)

    async def _delete(self, uri: str) -> None:
        """Handle a DELETE request to the TRMNL API."""
        await self._request(uri, method=METH_DELETE)

    async def get_devices(self) -> list[Device]:
        """Retrieve the list of devices."""
        result = await self._get("devices")
        return DevicesResponse.from_json(result).data

    async def get_device(self, device_id: int) -> Device:
        """Retrieve a single device by ID."""
        result = await self._get(f"devices/{device_id}")
        return DeviceResponse.from_json(result).data

    async def update_device(
        self,
        device_id: int,
        *,
        sleep_mode_enabled: bool | None = None,
        sleep_start_time: int | None = None,
        sleep_end_time: int | None = None,
        percent_charged: float | None = None,
    ) -> None:
        """Update a device."""
        payload: dict[str, Any] = {}
        if sleep_mode_enabled is not None:
            payload["sleep_mode_enabled"] = sleep_mode_enabled
        if sleep_start_time is not None:
            payload["sleep_start_time"] = sleep_start_time
        if sleep_end_time is not None:
            payload["sleep_end_time"] = sleep_end_time
        if percent_charged is not None:
            payload["percent_charged"] = percent_charged
        await self._patch(f"devices/{device_id}", payload)

    async def get_me(self) -> User:
        """Retrieve the current user."""
        result = await self._get("me")
        return UserResponse.from_json(result).data

    async def migrate_to_oauth(self, client_id: str, name: str) -> OAuthToken:
        """Trade the account API key for an OAuth token of the given client."""
        result = await self._post(
            "oauth/migrations", {"client_id": client_id, "name": name}
        )
        return OAuthToken.from_json(result)

    async def get_playlist_items(self) -> list[PlaylistItem]:
        """Retrieve all playlist items."""
        result = await self._get("playlists/items")
        return PlaylistItemsResponse.from_json(result).data

    async def update_playlist_item(self, item_id: int, *, visible: bool) -> None:
        """Update a playlist item's visibility."""
        await self._patch(f"playlists/items/{item_id}", {"visible": visible})

    async def get_plugin_settings(
        self, plugin_id: int | None = None
    ) -> list[PluginSetting]:
        """Retrieve plugin settings, optionally filtered by plugin_id."""
        uri = "plugin_settings"
        if plugin_id is not None:
            uri = f"{uri}?plugin_id={plugin_id}"
        result = await self._get(uri)
        return PluginSettingsResponse.from_json(result).data

    async def create_plugin_setting(
        self,
        name: str,
        plugin_id: int | None = None,
        *,
        plugin_keyname: str | None = None,
    ) -> PluginSetting:
        """Create a new plugin setting by plugin id, or by a native plugin's keyname."""
        payload = {"plugin_id": plugin_id, "plugin_keyname": plugin_keyname}
        result = await self._post(
            "plugin_settings",
            {"name": name}
            | {key: value for key, value in payload.items() if value is not None},
        )
        return PluginSettingResponse.from_json(result).data

    async def delete_plugin_setting(self, plugin_setting_id: int) -> None:
        """Delete a plugin setting."""
        await self._delete(f"plugin_settings/{plugin_setting_id}")

    async def update_plugin_setting_data(
        self, plugin_setting_id: int, data: dict[str, Any]
    ) -> None:
        """Send merge variables to a webhook plugin setting."""
        await self._post(
            f"plugin_settings/{plugin_setting_id}/data", {"merge_variables": data}
        )

    async def update_plugin_setting_markup(
        self, plugin_setting_id: int, size: str, content: str
    ) -> None:
        """Write the markup of one size, such as markup_full."""
        await self._put(
            f"plugin_settings/{plugin_setting_id}/markup/{size}", {"content": content}
        )

    async def update_plugin_setting_fields(
        self, plugin_setting_id: int, fields: dict[str, Any]
    ) -> None:
        """Update the form fields of a plugin setting, such as strategy."""
        await self._patch(
            f"plugin_settings/{plugin_setting_id}/settings", {"fields": fields}
        )

    async def close(self) -> None:
        """Close open client session."""
        if self.session and self._close_session:
            await self.session.close()

    async def __aenter__(self) -> Self:
        """Async enter.

        Returns
        -------
            The TRMNLClient object.

        """
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Async exit.

        Args:
        ----
            _exc_info: Exec type.

        """
        await self.close()

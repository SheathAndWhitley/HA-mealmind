"""Polls the backend for tonight's suggestion."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import MealmindClient, MealmindError
from .const import DOMAIN, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

type MealmindConfigEntry = ConfigEntry[MealmindCoordinator]


class MealmindCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Data is the backend's recipe summary for tonight."""

    config_entry: MealmindConfigEntry

    def __init__(self, hass: HomeAssistant, entry: MealmindConfigEntry, client: MealmindClient) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=SCAN_INTERVAL)
        self.client = client

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.client.tonight()
        except MealmindError as err:
            raise UpdateFailed(str(err)) from err

"""Mealmind: local recipe suggestions from the Mealmind backend."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import MealmindClient, MealmindError
from .const import (ATTR_COMMENT, ATTR_CONFIG_ENTRY_ID, ATTR_RATING, ATTR_RECIPE_ID, ATTR_USER,
                    CONF_URL, CONF_USER, DOMAIN, SERVICE_RATE_MEAL, SERVICE_REROLL)
from .coordinator import MealmindConfigEntry, MealmindCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

RATE_SCHEMA = vol.Schema({
    vol.Required(ATTR_RATING): vol.All(vol.Coerce(int), vol.Range(min=1, max=5)),
    vol.Optional(ATTR_RECIPE_ID): vol.All(vol.Coerce(int), vol.Range(min=1)),
    vol.Optional(ATTR_COMMENT): vol.All(cv.string, vol.Length(max=500)),
    vol.Optional(ATTR_USER): vol.All(cv.string, vol.Length(max=100)),
    vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
})
REROLL_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services once; they act on a chosen (or the only) Mealmind entry."""

    def _coordinator(call: ServiceCall) -> MealmindCoordinator:
        entries = [e for e in hass.config_entries.async_loaded_entries(DOMAIN)]
        if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
            entries = [e for e in entries if e.entry_id == entry_id]
        if len(entries) != 1:
            raise ServiceValidationError(
                "No loaded Mealmind entry found" if not entries
                else "Several Mealmind entries are set up: pass config_entry_id")
        return entries[0].runtime_data

    async def rate_meal(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(call)
        recipe_id = call.data.get(ATTR_RECIPE_ID)
        if recipe_id is None:  # default: tonight's suggestion
            recipe_id = (coordinator.data or {}).get("recipe_id")
        if recipe_id is None:
            raise ServiceValidationError("No recipe_id given and no current suggestion")
        try:
            result = await coordinator.client.rate(
                int(recipe_id), call.data[ATTR_RATING],
                user=call.data.get(ATTR_USER), comment=call.data.get(ATTR_COMMENT))
        except MealmindError as err:
            raise HomeAssistantError(f"Rating failed: {err}") from err
        return result if call.return_response else None

    async def reroll(call: ServiceCall) -> None:
        coordinator = _coordinator(call)
        try:
            data = await coordinator.client.reroll()
        except MealmindError as err:
            raise HomeAssistantError(f"Reroll failed: {err}") from err
        coordinator.async_set_updated_data(data)

    hass.services.async_register(DOMAIN, SERVICE_RATE_MEAL, rate_meal, schema=RATE_SCHEMA,
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, SERVICE_REROLL, reroll, schema=REROLL_SCHEMA)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MealmindConfigEntry) -> bool:
    client = MealmindClient(async_get_clientsession(hass), entry.data[CONF_URL],
                            entry.data.get(CONF_USER))
    try:
        await client.health()
    except MealmindError as err:
        raise ConfigEntryNotReady(str(err)) from err
    coordinator = MealmindCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MealmindConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

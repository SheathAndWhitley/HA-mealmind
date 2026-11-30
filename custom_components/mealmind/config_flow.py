"""Config flow: point Home Assistant at the Mealmind backend on the LAN."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import MealmindClient, MealmindError
from .const import CONF_URL, CONF_USER, DEFAULT_URL, DOMAIN


class MealmindConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_URL].strip().rstrip("/")
            user = (user_input.get(CONF_USER) or "").strip()
            if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
                errors[CONF_URL] = "invalid_url"
            else:
                await self.async_set_unique_id(f"{url.lower()}|{user}")
                self._abort_if_unique_id_configured()
                client = MealmindClient(async_get_clientsession(self.hass), url, user)
                try:
                    await client.health()
                except MealmindError:
                    errors["base"] = "cannot_connect"
                else:
                    title = f"Mealmind ({user})" if user else "Mealmind"
                    return self.async_create_entry(title=title,
                                                   data={CONF_URL: url, CONF_USER: user})

        schema = vol.Schema({
            vol.Required(CONF_URL, default=(user_input or {}).get(CONF_URL, DEFAULT_URL)): str,
            vol.Optional(CONF_USER, default=(user_input or {}).get(CONF_USER, "")): str,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

"""Config flow, sensor and services of custom_components/mealmind against a mocked backend."""

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mealmind.const import DOMAIN

URL = "http://mealmind.local:8099"
TONIGHT = {"recipe_id": 7, "title": "Gnocchi cacio e pepe", "total_minutes": 10,
           "tags": ["vegetarian"], "image_url": "http://img/x.jpg", "date": "2026-11-30"}


def mock_backend(aioclient_mock):
    aioclient_mock.get(f"{URL}/api/health", json={"status": "ok", "recipes": 150})
    aioclient_mock.get(f"{URL}/api/suggestion/tonight", json=TONIGHT)


async def setup_entry(hass, aioclient_mock):
    mock_backend(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, title="Mealmind", data={"url": URL, "user": ""}, unique_id=f"{URL}|")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_config_flow(hass, aioclient_mock):
    mock_backend(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL + "/", "user": ""})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"url": URL, "user": ""}


async def test_config_flow_cannot_connect(hass, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/health", status=500, json={"error": "boom"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL, "user": ""})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_sensor(hass, aioclient_mock):
    await setup_entry(hass, aioclient_mock)
    state = hass.states.get("sensor.mealmind_tonight_s_suggestion")
    assert state is not None, hass.states.async_entity_ids("sensor")
    assert state.state == "Gnocchi cacio e pepe"
    assert state.attributes["recipe_id"] == 7
    assert state.attributes["entity_picture"] == "http://img/x.jpg"


async def test_rate_meal_defaults_to_tonight(hass, aioclient_mock):
    await setup_entry(hass, aioclient_mock)
    aioclient_mock.post(f"{URL}/api/recipes/7/rate", status=201,
                        json={"ok": True, "rating_id": 1, "recipe_id": 7, "rating": 4})
    response = await hass.services.async_call(
        DOMAIN, "rate_meal", {"rating": 4, "comment": "lovely"}, blocking=True,
        return_response=True)
    assert response["rating_id"] == 1
    method, url, body, _ = aioclient_mock.mock_calls[-1]
    assert str(url) == f"{URL}/api/recipes/7/rate"
    assert body == {"rating": 4, "comment": "lovely"}


async def test_rate_meal_backend_error(hass, aioclient_mock):
    await setup_entry(hass, aioclient_mock)
    aioclient_mock.post(f"{URL}/api/recipes/3/rate", status=501,
                        json={"error": "rating storage is not available yet"})
    with pytest.raises(HomeAssistantError, match="not available yet"):
        await hass.services.async_call(DOMAIN, "rate_meal", {"rating": 2, "recipe_id": 3},
                                       blocking=True)


async def test_reroll(hass, aioclient_mock):
    await setup_entry(hass, aioclient_mock)
    aioclient_mock.post(f"{URL}/api/suggestion/tonight/reroll",
                        json={**TONIGHT, "recipe_id": 8, "title": "Dal"})
    await hass.services.async_call(DOMAIN, "reroll_suggestion", {}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mealmind_tonight_s_suggestion").state == "Dal"

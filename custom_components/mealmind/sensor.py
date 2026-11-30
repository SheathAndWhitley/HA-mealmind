"""Tonight's suggestion sensor: state is the recipe title."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_URL, DOMAIN
from .coordinator import MealmindConfigEntry, MealmindCoordinator

ATTRIBUTES = ("recipe_id", "description", "servings", "prep_minutes", "cook_minutes",
              "total_minutes", "continent", "tags", "web_url", "source_url", "image_url", "date")


async def async_setup_entry(hass: HomeAssistant, entry: MealmindConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    async_add_entities([TonightSuggestionSensor(entry.runtime_data)])


class TonightSuggestionSensor(CoordinatorEntity[MealmindCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "tonight"
    _attr_icon = "mdi:silverware-fork-knife"

    def __init__(self, coordinator: MealmindCoordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_tonight"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name=entry.title, manufacturer="Mealmind",
            entry_type=DeviceEntryType.SERVICE, configuration_url=entry.data[CONF_URL])

    @property
    def native_value(self) -> str | None:
        title = (self.coordinator.data or {}).get("title")
        return title[:255] if title else None  # HA state limit

    @property
    def entity_picture(self) -> str | None:
        return (self.coordinator.data or {}).get("image_url")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {key: data.get(key) for key in ATTRIBUTES}

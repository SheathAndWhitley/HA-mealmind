"""Constants for the Mealmind integration."""

from datetime import timedelta

DOMAIN = "mealmind"

CONF_URL = "url"
CONF_USER = "user"

DEFAULT_URL = "http://192.168.1.10:8099"
SCAN_INTERVAL = timedelta(minutes=15)
REQUEST_TIMEOUT = 10

ATTR_RECIPE_ID = "recipe_id"
ATTR_RATING = "rating"
ATTR_COMMENT = "comment"
ATTR_USER = "user"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

SERVICE_RATE_MEAL = "rate_meal"
SERVICE_REROLL = "reroll_suggestion"

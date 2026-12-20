"""Constants for Kindle Sync for Music Assistant."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "kindle_sync"

CONF_MARKETPLACE: Final = "marketplace"
CONF_CUSTOMER_ID: Final = "customer_id"
CONF_ADP_TOKEN: Final = "adp_token"
CONF_DEVICE_PRIVATE_KEY: Final = "device_private_key"
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_DEVICE_SERIAL: Final = "device_serial"
CONF_REDIRECT_URL: Final = "redirect_url"

# Marketplace key (Amazon top-level domain) -> OpenID locale code used in the
# ``openid.assoc_handle`` of the sign-in URL. Only ``de`` was verified against a
# real account; the others follow the Amazon naming scheme (unverified).
MARKETPLACES: Final[dict[str, str]] = {
    "de": "de",
    "com": "us",
    "co.uk": "uk",
    "fr": "fr",
    "it": "it",
    "es": "es",
    "ca": "ca",
    "com.au": "au",
    "co.jp": "jp",
}

# ISO country (``hass.config.country``) -> marketplace preselected in the form.
# Other countries preselect ``com``; the user can always choose.
COUNTRY_MARKETPLACE: Final[dict[str, str]] = {
    "DE": "de",
    "AT": "de",
    "CH": "de",
    "US": "com",
    "GB": "co.uk",
    "FR": "fr",
    "IT": "it",
    "ES": "es",
    "CA": "ca",
    "AU": "com.au",
    "JP": "co.jp",
}

# Kindle for iOS device identity; the Kindle sync service only accepts this one.
DEVICE_TYPE: Final = "AGZZ1ST63LKBW"
DEVICE_NAME: Final = "Home Assistant Kindle Sync"
# Amazon expands the macros to e.g. "Jane's" and de-duplicates the name.
DEVICE_NAME_TEMPLATE: Final = (
    "%FIRST_NAME%%FIRST_NAME_POSSESSIVE_STRING%%DUPE_STRATEGY_1ST%" + DEVICE_NAME
)
APP_NAME: Final = "Kindle for iOS"
APP_VERSION: Final = "6.38.0.100"
SOFTWARE_VERSION: Final = "1184366692"
OS_VERSION: Final = "14.4"
DEVICE_MODEL: Final = "iPhone"
# App identity for the access token refresh (as sent by Audible apps).
TOKEN_APP_NAME: Final = "Audible"
TOKEN_APP_VERSION: Final = "4.60"

SIDECAR_URL: Final = "https://cde-ta-g7g.amazon.com/FionaCDEServiceEngine/sidecar"
SIDECAR_TYPE: Final = "AUDI"
LAST_HEARD_RECORD: Final = "audible.last_heard"

STORAGE_VERSION: Final = 1

# Music Assistant (HA integration domain, provider domain of Audible items).
MA_DOMAIN: Final = "music_assistant"
AUDIBLE_PROVIDER: Final = "audible"
ISSUE_MA_NOT_FOUND: Final = "music_assistant_not_found"

WRITE_INTERVAL_SECONDS: Final = 60
# A start seek happens only when Kindle and player differ by more than this.
SEEK_TOLERANCE_MS: Final = 3000
# Consecutive 404 answers of the start read (each after the client's retries)
# that count as "this book has no position yet".
NOT_FOUND_LIMIT: Final = 5

DIRECTION_TO_KINDLE: Final = "to_kindle"
DIRECTION_FROM_KINDLE: Final = "from_kindle"

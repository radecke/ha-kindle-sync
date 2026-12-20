"""Fixtures for the Home Assistant tests."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Home Assistant test helpers: ``pytest-homeassistant-custom-component`` up to
# HA 2026.10, ``pytest-homeassistant`` from 2026.11. Install only ONE of them
# per venv (they register overlapping plugins).
try:
    import pytest_homeassistant_custom_component  # noqa: F401
except ImportError:  # pragma: no cover
    try:
        import pytest_homeassistant
        import pytest_homeassistant.common
    except ImportError:
        HAS_HA = False
    else:
        sys.modules["pytest_homeassistant_custom_component"] = pytest_homeassistant
        sys.modules["pytest_homeassistant_custom_component.common"] = (
            pytest_homeassistant.common
        )
        HAS_HA = True
else:
    HAS_HA = True


def pytest_configure(config: pytest.Config) -> None:
    """Fail loudly without a test package (the HA tests would only be skipped)."""
    if not HAS_HA:
        raise pytest.UsageError(
            "No Home Assistant test package installed: install "
            "pytest-homeassistant-custom-component (HA <= 2026.10) or "
            "pytest-homeassistant (HA >= 2026.11), matching the HA version."
        )


if HAS_HA:
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.kindle_sync.const import (
        CONF_ADP_TOKEN,
        CONF_CUSTOMER_ID,
        CONF_DEVICE_PRIVATE_KEY,
        CONF_DEVICE_SERIAL,
        CONF_MARKETPLACE,
        CONF_REFRESH_TOKEN,
        DOMAIN,
    )
    from homeassistant.core import HomeAssistant

    from .const import ADP_TOKEN, CUSTOMER_ID, DEVICE_KEY_PEM

    @pytest.fixture(autouse=True)
    def auto_enable_custom_integrations(enable_custom_integrations):
        """Load custom_components/ in every HA test."""
        yield

    @pytest.fixture
    def entry(hass: HomeAssistant) -> MockConfigEntry:
        """A configured Amazon account."""
        e = MockConfigEntry(
            domain=DOMAIN,
            title="Test User",
            unique_id=CUSTOMER_ID,
            data={
                CONF_MARKETPLACE: "de",
                CONF_CUSTOMER_ID: CUSTOMER_ID,
                CONF_ADP_TOKEN: ADP_TOKEN,
                CONF_DEVICE_PRIVATE_KEY: DEVICE_KEY_PEM,
                CONF_REFRESH_TOKEN: "Atnr|REFRESH",
                CONF_DEVICE_SERIAL: "SERIAL",
            },
        )
        e.add_to_hass(hass)
        return e

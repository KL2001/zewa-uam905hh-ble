"""
Switch platform: pause / resume automatic downloads.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
The cuff deletes (or stops offering) a reading once it has been
delivered, and only one client can talk to it at a time. This switch
lets the user stop Home Assistant from connecting, for example to:
  • build up several stored readings and test batch downloads, or
  • let the vendor phone app sync without Home Assistant taking the
    readings first.
Turn it back on, then take one more measurement: the cuff is only
connectable for ~60 s after a measurement, and that advertisement is
what triggers the download of everything stored.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
The switch flips coordinator.download_enabled, which _needs_poll()
checks on every advertisement. State is restored across restarts via
RestoreEntity. The entity is always available (it is a setting, not a
measurement) and sits in the CONFIG entity category.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import CONF_ADDRESS, STATE_OFF, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import CuffConfigEntry
from .const import DOMAIN
from .coordinator import CuffCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CuffConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the auto-download switch for this cuff."""
    async_add_entities(
        [AutoDownloadSwitch(entry.runtime_data, entry.data[CONF_ADDRESS])]
    )


class AutoDownloadSwitch(SwitchEntity, RestoreEntity):
    """On = download readings automatically when the cuff advertises."""

    _attr_has_entity_name = True
    _attr_name = "Auto-download"
    _attr_icon = "mdi:download-circle"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, coordinator: CuffCoordinator, address: str) -> None:
        self._coordinator = coordinator
        self._attr_unique_id = f"{DOMAIN}_{address.replace(':', '')}_auto_download"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            name=coordinator.profile.model,
            manufacturer=coordinator.profile.manufacturer,
            model=coordinator.profile.model,
        )

    @property
    def is_on(self) -> bool:
        return self._coordinator.download_enabled

    async def async_added_to_hass(self) -> None:
        """Restore the last choice after a restart."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._coordinator.download_enabled = last.state != STATE_OFF

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._coordinator.download_enabled = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._coordinator.download_enabled = False
        self.async_write_ha_state()

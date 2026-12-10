"""
Config flow for Transtek-based Bluetooth blood pressure monitors.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Guides the user through adding the integration to HA. Because
the cuff requires no pairing, PIN, account, or credentials of
any kind, the entire setup flow is just two steps:

  1. HA's Bluetooth integration auto-discovers the device by
     matching its advertised service UUID (0x7809) against the
     bluetooth matcher declared in manifest.json.

  2. A single confirmation screen is shown to the user ("Your
     UAM-905HH detected at CD:60:35:12:48:A2 — add it?").
     The user clicks Submit and setup is complete.

No manual entry, no credentials, no options screen.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
HA's Bluetooth integration calls async_step_bluetooth() whenever
a BLE advertisement matches a rule in our manifest.json bluetooth
block. We use the device's MAC address as the unique_id so that
HA deduplicates correctly — if the device is seen multiple times
(e.g. via different proxies), only one config entry is created.

async_set_unique_id() + _abort_if_unique_id_configured() handle
the deduplication cleanly: if an entry already exists for this
MAC, the flow is aborted silently rather than creating a duplicate.

_set_confirm_only() tells HA's UI that this step has no input
fields — it is a pure confirmation screen. The description text
shown to the user comes from translations/en.json.

async_step_user() (manual setup) aborts immediately — this
integration can only be set up via Bluetooth auto-discovery
since there is no other way to find the device without a scan.
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS

from .const import CONF_PROFILE, DOMAIN
from .profiles import PROFILES, profile_for_service_uuids

_LOGGER = logging.getLogger(__name__)


class CuffConfigFlow(ConfigFlow, domain=DOMAIN):
    """
    Config flow for supported Bluetooth blood pressure monitors.

    Business intent: handle the one-time setup process of enrolling
    a discovered cuff into HA with minimal user friction.

    Technical note: the domain= argument to ConfigFlow must match
    DOMAIN in const.py and the folder name under custom_components/.
    HA uses this to route config_entries.flow.async_init() calls to
    the correct flow class.
    """

    VERSION = 1  # Increment this if the config entry data schema changes

    def __init__(self) -> None:
        """Initialise flow state."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_address: str | None = None
        self._profile_key: str | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """
        Handle a Bluetooth auto-discovery event.

        Business intent: called by HA when our service UUID is seen
        in a BLE advertisement. Captures the device address and
        moves to the confirmation step.

        Technical note: async_set_unique_id() registers the MAC
        address as this flow's unique identifier. If a config entry
        already exists with the same unique_id, _abort_if_unique_id_
        configured() exits the flow silently — the device is already
        set up and no duplicate entry should be created.
        """
        profile = profile_for_service_uuids(discovery_info.service_uuids)
        if profile is None:
            return self.async_abort(reason="not_supported")
        self._profile_key = profile.key
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()

        self._discovery_info = discovery_info
        self._discovered_address = discovery_info.address

        _LOGGER.debug(
            "Blood pressure monitor discovered at %s — starting config flow",
            discovery_info.address,
        )

        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """
        Show confirmation screen and create the config entry on submit.

        Business intent: gives the user a chance to confirm they want
        to add this specific device before HA starts connecting to it.

        Technical note: _set_confirm_only() tells the HA UI to render
        a simple Submit/Cancel dialog with no input fields. The
        description text is pulled from translations/en.json using
        the step id "bluetooth_confirm". description_placeholders
        populates the {address} token in that string.

        When user_input is not None, the user clicked Submit —
        create the config entry with the device address stored under
        CONF_ADDRESS. The entry title appears in Settings → Devices.
        """
        assert self._discovered_address is not None
        assert self._profile_key is not None

        if user_input is not None:
            return self.async_create_entry(
                title=PROFILES[self._profile_key].model,
                data={
                    CONF_ADDRESS: self._discovered_address,
                    CONF_PROFILE: self._profile_key,
                },
            )

        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"address": self._discovered_address},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """
        Handle an attempt to add the integration manually.

        Business intent: the cuff is only discoverable via BLE
        scanning — there is no IP address, hostname, or token to
        enter manually. Direct users to ensure Bluetooth is active
        and to take a measurement to make the device visible.

        Technical note: aborting with "no_devices_found" causes HA
        to display the corresponding message from translations/en.json,
        informing the user what to do rather than showing a blank form.
        """
        return self.async_abort(reason="no_devices_found")

"""
Coordinator for Transtek-based Bluetooth blood pressure monitors.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
This file is the heart of the integration. Its job is to:

1.  Watch for the device to start advertising over BLE. The cuff
    only advertises meaningfully after the user completes a
    measurement — it stays connectable for ~60 seconds, then shuts
    off. An advertisement is not background noise; it is the device
    signaling "I have data and I am ready to be read."

2.  The moment an advertisement is seen from an enrolled device,
    initiate a BLE connection and run the data-retrieval protocol:
      a. Subscribe to the reading and marker GATT characteristics.
      b. Wait for the device to send a session challenge.
      c. Compute the unlock command (byte-reversal of the challenge).
      d. Write the unlock command to trigger the data dump.
      e. Collect one or more reading notifications.
      f. Anchor all timestamps to the host computer clock.
      g. Store the result and push updates to HA sensor entities.

3.  If a connection attempt fails (device already shut off, proxy
    lost sight of it, etc.), silently back off — the next
    advertisement will trigger a fresh attempt.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
HA Coordinator choice: ActiveBluetoothDataUpdateCoordinator
    The "Active" variant is correct here because the device's data
    is only available via an active GATT connection — BLE advertisements
    carry no measurement payload. The coordinator's passive advertisement
    listener (_async_handle_bluetooth_event) is the trigger; the
    active poll (_async_download) does the actual work.

Advertisement-as-trigger design (verified against HA 2026.12.1 source):
    The base class ActiveBluetoothDataUpdateCoordinator already does
    the wiring. Its _async_handle_bluetooth_event() runs on EVERY
    advertisement from our address, marks the device available, stores
    the latest service info, calls our needs_poll method, and — if that
    returns True — schedules our poll through a built-in Debouncer
    (10 s cooldown, runs in the background). We therefore must NOT
    override _async_handle_bluetooth_event: doing so without calling
    super() silently disables both availability tracking and polling.
    The device's own behaviour (it only advertises for ~60 s after a
    measurement) is the natural rate limiter; the debouncer retries a
    failed download while the device is still advertising.

Device specifics (UUIDs, reading layout, challenge/unlock):
    live in a DeviceProfile (see models.py and profiles/). This file is
    device-neutral. For the Transtek 995BT001 the challenge scheme is:
    The device sends a 5-byte challenge on characteristic 00008a82
    immediately after connection:  a1  b1  b2  b3  b4  00...
    The correct unlock command is: 02  b4  b3  b2  b1
    (bytes [1:5] reversed, prefixed with 0x02). Confirmed across
    multiple BLE capture sessions. Falls back to a known-working
    value if no challenge is received.

Timestamp methodology (see protocol doc Section 7):
    The device has no reliable real-time clock. Instead:
    - The last reading received is anchored to the host clock at
      the moment of receipt.
    - Earlier readings in the same batch are back-calculated using
      the relative_seconds field (a device-internal counter that
      is reliable for within-session ordering only).
    - Non-monotonic relative_seconds are flagged in the log.

ESPHome Bluetooth Proxy compatibility:
    The connection is made with bleak_retry_connector.establish_connection()
    on the BLEDevice that HA's Bluetooth layer hands us in the service
    info. That object is transparently routed through a local adapter
    or an ESPHome proxy, so no proxy-specific code is needed.

Poll contract:
    The base class stores whatever _async_download() RETURNS in self.data and
    then notifies listeners itself, so the poll must return a CuffData
    (the unchanged previous one if nothing new arrived) and must not call
    async_update_listeners() on its own.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_scanner_devices_by_address,
)
from homeassistant.components.bluetooth.active_update_coordinator import (
    ActiveBluetoothDataUpdateCoordinator,
)
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .stats import async_import_history
from .models import CuffData, DeviceProfile, Reading

# ──────────────────────────────────────────────────────────────
# Coordinator
# ──────────────────────────────────────────────────────────────

# The cuff stays connectable ~60 s; leave margin to read the batch.
CONNECT_BUDGET = 45.0
ATTEMPT_TIMEOUT = 20.0

class CuffCoordinator(ActiveBluetoothDataUpdateCoordinator[CuffData]):
    """
    Manages all BLE communication with the cuff described by its DeviceProfile.

    Business intent: single point of contact between HA's Bluetooth
    stack and the physical cuff. Watches for advertisements, connects
    when data is available, retrieves readings, and publishes results
    to sensor entities.

    Technical note: the base class provides the advertisement watcher,
    availability tracking, the debounced poll dispatch and ESPHome-proxy
    routing. We supply only _needs_poll() (when to connect) and
    _async_download() (what to do once connected).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        address: str,
        profile: DeviceProfile,
    ) -> None:
        """
        Initialise the coordinator.

        Business intent: needs only the MAC address — the cuff is
        almost never advertising, so we must not require it to be
        visible at setup time.

        Technical note: connectable=True requires a scanner that can
        open GATT connections (local adapter or ESPHome proxy).
        mode=ACTIVE asks the scanner to send scan requests so we get
        full advertisement data.
        """
        super().__init__(
            hass,
            logger,
            address=address,
            mode=BluetoothScanningMode.ACTIVE,
            needs_poll_method=self._needs_poll,
            poll_method=self._async_download,
            connectable=True,
        )
        self.profile = profile
        # Set by the Auto-download switch; when False no connection is made.
        self.download_enabled = True
        # Set by the Sync-clock switch; when True the cuff's clock is set to
        # the host's local time during each download (default off).
        self.sync_clock = False
        self._busy = False  # a download session is running
        self._last_advert_log = 0.0  # rate limit for the per-advert log line
        # Durable, timestamped history of every distinct reading ever seen.
        self.history: list[Reading] = []
        self._known: set[tuple] = set()
        self._store: Store[list[dict]] = Store(
            hass, 1, f"{DOMAIN}_{address.replace(':', '').lower()}"
        )
        # Scanner (room) the cuff was last downloaded through; tried first.
        self.last_good_source: str | None = None
        self._meta_store: Store[dict] = Store(
            hass, 1, f"{DOMAIN}_{address.replace(':', '').lower()}_meta"
        )
        # Empty until the first successful download; entities treat
        # last_reading=None as "no data yet".
        self.data = CuffData()

    # ── Persistent history ─────────────────────────────────────

    async def async_load_history(self) -> None:
        """
        Load saved readings and restore the latest one as current state.

        Business intent: the user wants a datetime-stamped history that
        survives restarts, and the last known reading to show immediately
        after a restart instead of waiting for the next measurement.
        """
        meta = await self._meta_store.async_load() or {}
        self.last_good_source = meta.get("last_good_source")
        raw = await self._store.async_load() or []
        self.history = sorted(
            (Reading.from_dict(r) for r in raw), key=lambda r: r.timestamp
        )
        self._known = {r.identity() for r in self.history}
        if self.history:
            self.data = CuffData(last_reading=self.history[-1])

    # ── Route selection ────────────────────────────────────────

    def _ranked_routes(self, service_info: BluetoothServiceInfoBleak) -> list:
        """
        Return every connectable scanner that currently hears the cuff,
        best candidate first.

        Business intent: the cuff is only connectable for ~60 s, and each
        household has several radios (rooms). Try the room the cuff was
        last downloaded through first, then the strongest signal, and
        never waste the window on a radio that can barely hear it.

        Technical note: async_scanner_devices_by_address() lists every
        scanner with a live sighting, each with its own BLEDevice and
        RSSI. Sort key: last-known-good scanner first, then RSSI
        descending. A scanner whose BLEDevice is bound to that scanner
        makes habluetooth route the connection through it.
        """
        routes = list(
            async_scanner_devices_by_address(self.hass, self.address, connectable=True)
        )
        routes.sort(
            key=lambda sd: (
                sd.scanner.source != self.last_good_source,
                -(sd.advertisement.rssi if sd.advertisement.rssi is not None else -127),
            )
        )
        return routes

    async def _async_connect_best_route(
        self, service_info: BluetoothServiceInfoBleak
    ):
        """
        Connect through the ranked scanners, failing over on error.

        Technical note: one establish_connection() attempt-pair per
        scanner, each capped at ATTEMPT_TIMEOUT, all within CONNECT_BUDGET
        seconds of the first advert. Rankings are re-read each round
        because proxies come and go during the window. Raises the last
        error if the budget runs out.
        """
        deadline = time.monotonic() + CONNECT_BUDGET
        last_err: Exception | None = None
        tried: dict[str, int] = {}
        while time.monotonic() < deadline:
            routes = self._ranked_routes(service_info)
            if not routes:
                fallback = async_ble_device_from_address(
                    self.hass, self.address, connectable=True
                )
                if fallback is None:
                    await asyncio.sleep(1.0)
                    continue
                self.logger.info("Cuff: no per-scanner info; using default route")
                try:
                    return await establish_connection(
                        BleakClientWithServiceCache, fallback, self.address,
                        max_attempts=2,
                    )
                except Exception as err:  # noqa: BLE001
                    last_err = err
                    await asyncio.sleep(1.0)
                    continue
            # Prefer a scanner we have tried least; ties keep rank order.
            sd = min(routes, key=lambda r: tried.get(r.scanner.source, 0))
            source = sd.scanner.source
            tried[source] = tried.get(source, 0) + 1
            self.logger.info(
                "Cuff: connecting via %s (rssi %s, attempt %d, %d scanner(s) hear it: %s)",
                source, sd.advertisement.rssi, tried[source], len(routes),
                ", ".join(f"{r.scanner.source}@{r.advertisement.rssi}" for r in routes),
            )
            remaining = deadline - time.monotonic()
            try:
                async with asyncio.timeout(min(ATTEMPT_TIMEOUT, remaining)):
                    client = await establish_connection(
                        BleakClientWithServiceCache,
                        sd.ble_device,
                        self.address,
                        max_attempts=2,
                    )
            except Exception as err:  # noqa: BLE001 - includes TimeoutError
                last_err = err
                self.logger.warning(
                    "Cuff: connection via %s failed: %r", source, err
                )
                continue
            self.last_good_source = source
            self.hass.async_create_task(self._async_save_meta())
            return client
        raise last_err or TimeoutError("cuff not reachable within connect budget")

    async def _async_save_meta(self) -> None:
        """Persist the last-known-good scanner so the preference survives restarts."""
        await self._meta_store.async_save({"last_good_source": self.last_good_source})

    # ── Handshake and timestamps ───────────────────────────────

    def _session_writes(
        self, p: DeviceProfile, challenge: bytes | None, cuff_clock: int | None
    ) -> list[bytes]:
        """
        Build the writes that answer the cuff's challenge.

        Business intent: always unlock the cuff so it releases readings;
        optionally also correct its clock, as the vendor app does on every
        sync.

        Technical note: default = echo the cuff's own clock (unlocks, changes
        nothing — the behaviour of 1.0.x). With sync_clock on: challenge
        response (0x20) then the 0x02 time command carrying the host's local
        wall-clock seconds since 2010-01-01.
        """
        if cuff_clock is not None:
            host_local = dt_util.now().replace(tzinfo=None)
            if p.cuff_epoch is not None:
                drift = cuff_clock - int((host_local - p.cuff_epoch).total_seconds())
                self.logger.info(
                    "Cuff: clock reads %s, host %s (cuff is %+d s from host)",
                    (p.cuff_epoch + timedelta(seconds=cuff_clock)).strftime("%Y-%m-%d %H:%M:%S"),
                    host_local.strftime("%Y-%m-%d %H:%M:%S"),
                    drift,
                )
            if self.sync_clock:
                writes: list[bytes] = []
                response = p.auth_response(self.address, cuff_clock)
                if response:
                    writes.append(response)
                command = p.set_time_command(host_local)
                if command:
                    writes.append(command)
                    self.logger.info("Cuff: setting cuff clock to host time")
                    return writes
        unlock = p.compute_unlock(challenge)
        return [unlock] if unlock is not None else []

    @staticmethod
    def _stamp(reading: Reading) -> int:
        """Best available ordering key for a reading."""
        return reading.cuff_seconds if reading.cuff_seconds is not None else reading.relative_seconds

    def _anchor_timestamps(
        self,
        batch: list[Reading],
        cuff_clock: int | None,
        cuff_clock_host: datetime | None,
    ) -> None:
        """
        Convert each reading's cuff time into a host-clock timestamp.

        Business intent: history must show when each measurement really
        happened, even when several were waiting on the cuff, and even if
        the cuff clock is wrong.

        Technical note: the challenge reports the cuff's clock at a moment
        we also know on the host clock. A reading taken (clock - t) seconds
        before that moment happened at host_time - (clock - t); any constant
        error in the cuff clock cancels. Cuff times are minute-resolution.
        Fallback without a challenge: anchor the newest reading to "now".
        """
        stamped = [r for r in batch if r.cuff_seconds is not None]
        if cuff_clock is not None and cuff_clock_host is not None and len(stamped) == len(batch):
            for reading in batch:
                age = cuff_clock - reading.cuff_seconds
                if age < 0:
                    # Stamped later than the cuff's clock now says: the clock
                    # was changed (for example by the phone app) after this
                    # reading. Its true age is unknowable; use the session time.
                    self.logger.warning(
                        "Cuff: reading stamped %d s in the future of the cuff "
                        "clock (clock was changed since); timestamp set to now",
                        -age,
                    )
                    age = 0
                reading.timestamp = cuff_clock_host - timedelta(seconds=age)
            return
        anchor = batch[-1]
        anchor_time = datetime.now().astimezone()
        for reading in batch:
            delta = max(0, self._stamp(anchor) - self._stamp(reading))
            reading.timestamp = anchor_time - timedelta(seconds=delta)

    # ── Advertisement trigger ──────────────────────────────────

    def _needs_poll(
        self,
        service_info: BluetoothServiceInfoBleak,
        seconds_since_last_poll: float | None,
    ) -> bool:
        """
        Decide whether this advertisement should start a download.

        Business intent: the device only advertises during the ~60s
        post-measurement window, so an advertisement means "data is
        ready". We connect on (almost) every one.

        Technical note: the base class already refuses while HA is
        stopping and debounces repeat polls (10 s cooldown), so the
        only extra rules are: wait for HA to finish starting (entities
        must exist), and skip a second attempt within 15 s of the last
        one so a download that just succeeded is not repeated while
        the cuff is still shutting down.
        """
        want = (
            self.download_enabled
            and not self._busy
            and self.hass.state is CoreState.running
            and (seconds_since_last_poll is None or seconds_since_last_poll >= 15.0)
        )
        # INFO on purpose, but rate-limited: the cuff advertises many times a
        # second through several proxies. Decisions to download always log.
        now = time.monotonic()
        if want or now - self._last_advert_log >= 30.0:
            self._last_advert_log = now
            self.logger.info(
                "Cuff: advert via %s rssi %s connectable=%s; since last poll %s s; "
                "auto-download %s%s -> %s",
                service_info.source,
                service_info.rssi,
                service_info.connectable,
                None if seconds_since_last_poll is None else round(seconds_since_last_poll),
                "on" if self.download_enabled else "off",
                ", busy" if self._busy else "",
                "download" if want else "skip",
            )
        return want

    # ── Advertisement delivery ─────────────────────────────────

    @callback
    def _async_start(self) -> None:
        """
        Start the base callbacks, plus a per-advertisement subscription.

        Business intent: every measurement must trigger a download, however
        similar its advertisement is to the last one.

        Technical note: HA's normal callbacks fire only when an advertisement's
        content CHANGES (habluetooth drops identical repeats until the device
        has gone unavailable). The cuff advertises the same content each time,
        so after one download the next measurement was never delivered to us
        until a reload. habluetooth's per-address callback fires for every
        packet, so we also subscribe to that and feed the same handler.
        """
        super()._async_start()
        try:
            from habluetooth import get_manager

            unsub = get_manager().async_register_advertisement_callback(
                self._async_every_advert, self.address
            )
        except Exception as err:  # noqa: BLE001 - older HA: keep the base behaviour
            self.logger.warning(
                "Cuff: per-advert callbacks unavailable (%s); repeat "
                "measurements may need an integration reload",
                err,
            )
            return
        self._on_stop.append(unsub)

    @callback
    def _async_every_advert(self, service_info: BluetoothServiceInfoBleak) -> None:
        """Handle an advertisement, including repeats HA would have dropped."""
        self._async_handle_bluetooth_event(service_info, BluetoothChange.ADVERTISEMENT)

    async def _async_download(self, service_info: BluetoothServiceInfoBleak) -> CuffData:
        """Run one session; never two at once (adverts arrive from many proxies)."""
        if self._busy:
            return self.data
        self._busy = True
        try:
            return await self._async_download_session(service_info)
        finally:
            self._busy = False

    # ── Active connection and data retrieval ───────────────────

    # NOTE: do not rename this to _async_poll. The base class has its own
    # _async_poll(self) which the poll debouncer calls; shadowing it breaks
    # polling (TypeError: missing 'service_info').
    async def _async_download_session(
        self, service_info: BluetoothServiceInfoBleak
    ) -> CuffData:
        """
        Perform one complete measurement download session.

        Business intent: connect to the cuff, complete the
        challenge/unlock handshake, collect readings, compute
        timestamps, and hand the result to the sensor entities.

        Technical note — session flow:
          1. Pick HA's current best route to the device and connect with establish_connection().
          2. Subscribe to the profile's reading and marker characteristics.
          3. Wait up to 5 s for the a1 challenge on 00008a82
             (the first packet, a0[MAC]..., is only a connect notice).
          4. Write the computed unlock to the profile's write characteristic.
          5. Collect readings until the device disconnects itself —
             that is the normal end of a session, not an error.
          6. Anchor timestamps: last reading = now; earlier readings
             = now - (last_rel_sec - this_rel_sec) seconds.
          7. Return the new CuffData. The base class stores it in
             self.data and notifies the entities.
        Errors: BleakError and unexpected exceptions raised here are
        caught and logged once by the base class, which also retries on
        the next advertisement, so we let connection failures propagate.
        """
        challenge: bytes | None = None
        cuff_clock: int | None = None  # cuff clock carried by the challenge
        cuff_clock_host: datetime | None = None  # host time it arrived
        challenge_event = asyncio.Event()
        batch: list[Reading] = []

        def _marker_handler(_sender: object, data: bytes) -> None:
            """Capture the a1-prefixed session challenge; ignore a0 connect notices."""
            nonlocal challenge, cuff_clock, cuff_clock_host
            if self.profile.is_challenge(bytes(data)):
                challenge = bytes(data)
                cuff_clock = self.profile.challenge_clock(challenge)
                cuff_clock_host = datetime.now().astimezone()
                challenge_event.set()
                self.logger.debug("challenge received: %s", challenge[:5].hex())

        def _reading_handler(_sender: object, data: bytes) -> None:
            """Collect each 17-byte reading notification into the batch."""
            reading = self.profile.parse_reading(bytes(data))
            if reading:
                batch.append(reading)
                self.logger.debug(
                    "reading %s cuff_seconds=%s", reading.values, reading.cuff_seconds
                )

        # Give every scanner/proxy a moment to report the cuff, then try them
        # in preference order until one connects or the ~60 s window is spent.
        await asyncio.sleep(2.0)
        client = await self._async_connect_best_route(service_info)
        p = self.profile
        try:
            await client.start_notify(p.char_reading, _reading_handler)
            if p.char_marker:
                try:
                    await client.start_notify(p.char_marker, _marker_handler)
                except Exception as err:  # noqa: BLE001 - fallback unlock possible
                    self.logger.debug(
                        "marker subscribe failed (%s) — using fallback", err
                    )
                else:
                    try:
                        await asyncio.wait_for(
                            challenge_event.wait(), timeout=p.challenge_timeout
                        )
                    except TimeoutError:
                        self.logger.debug("no challenge received in time")

            if not client.is_connected:
                self.logger.debug("disconnected before unlock could be sent")
                return self.data

            if p.char_write:
                writes = self._session_writes(p, challenge, cuff_clock)
                for n, payload in enumerate(writes):
                    if n:
                        # The vendor app pauses between the response and the
                        # time command (it reads Device Information between).
                        await asyncio.sleep(0.3)
                    self.logger.info("Cuff: writing %s", payload.hex())
                    try:
                        # A write the cuff never acknowledges must not hang the
                        # session: a stuck download blocks every later advert.
                        async with asyncio.timeout(8):
                            await client.write_gatt_char(
                                p.char_write, payload, response=True
                            )
                    except TimeoutError:
                        self.logger.warning(
                            "Cuff: write %s timed out; ending session", payload.hex()
                        )
                        break

            # Device disconnects when done; allow time for the dump.
            for _ in range(p.session_timeout):
                await asyncio.sleep(1)
                if not client.is_connected:
                    self.logger.debug("device disconnected — end of session")
                    break
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001 - device usually already gone
                pass

        if not batch:
            self.logger.debug("session complete — no readings received")
            return self.data

        self._anchor_timestamps(batch, cuff_clock, cuff_clock_host)

        for i in range(1, len(batch)):
            if self._stamp(batch[i]) < self._stamp(batch[i - 1]):
                self.logger.warning(
                    "non-monotonic cuff times at reading %d "
                    "(%s < previous %s) — batch timestamps may be inaccurate",
                    i, self._stamp(batch[i]), self._stamp(batch[i - 1]),
                )
                break

        # Log everything the cuff sent so a batch can always be audited.
        for i, reading in enumerate(batch):
            self.logger.info(
                "Cuff: batch[%d/%d] %s cuff_seconds=%s -> %s",
                i + 1, len(batch), reading.values, reading.cuff_seconds,
                reading.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            )

        # The cuff may re-send readings it already delivered; keep only
        # ones never seen before so history has no duplicates.
        new = [r for r in batch if r.identity() not in self._known]
        if not new:
            self.logger.debug("Cuff: no new readings in this session")
            return self.data

        for reading in new:
            self._known.add(reading.identity())
            self.history.append(reading)
            # One bus event per new reading: automations or other
            # integrations can log it with its own timestamp.
            self.hass.bus.async_fire(f"{DOMAIN}_reading", reading.as_dict())
        self.history.sort(key=lambda r: r.timestamp)
        self._store.async_delay_save(
            lambda: [r.as_dict() for r in self.history], 1.0
        )

        async_import_history(
            self.hass, self.address, self.profile, self.history
        )

        latest = new[-1]
        self.logger.info(
            "Cuff: %d new of %d reading(s) — latest %s at %s",
            len(new), len(batch), latest.values,
            latest.timestamp.strftime("%Y-%m-%d %H:%M"),
        )
        return CuffData(last_reading=latest)

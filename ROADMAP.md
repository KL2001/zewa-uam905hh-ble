# Roadmap and open work

Last updated 2026-12-10. Everything here is **not done yet**. Confirmed protocol facts live in `README.md`.

## 1. Next up (small, no new captures needed)

1. **Decode the status byte in the integration.**
   - Keep the raw byte on every reading.
   - Add `movement` (bit 0) and `irregular_heartbeat` (bit 2) as explicit flags stored with each reading, and as attributes on the status sensor.
   - Status sensor state becomes `ok`, `movement`, `irregular_heartbeat` or `movement + irregular_heartbeat`.
   - Bump the history store version and default the new fields on old entries. `Reading.identity()` must keep matching old entries so history is not duplicated.
2. **Tag `v1.0.0`** once the above is in, with release notes.
3. **Rebuild service.** `transtek_bp.rebuild_statistics`: clear the four sensors' long-term statistics and re-import from stored history. Today bad statistics must be removed by hand in *Developer tools → Statistics* (time-range delete icon) and re-imported by restarting.
4. **Diagnostics download and repairs**, so field problems can be debugged without log spelunking.
5. **CI**: `hassfest` and the Marketplace validation action on every push.
6. **Tests** for profile parsing, config flow and the history/statistics logic against real HA test fixtures.

## 2. Status byte test plan

Current belief (see README, Section 6): bit 2 (`0x04`) = irregular heartbeat, bit 0 (`0x01`) = movement. Only bit 2 has a direct observation; bit 0 is inferred.

Run each condition several times with a note of the cuff's clock time per reading, then match log lines to notes:

| Condition | Expected status |
|---|---|
| Sit still, arm supported, no talking | 0 |
| Move or shake the arm during the deflation phase, or talk | 1 if bit 0 is movement |
| Irregular rhythm | 4 (cannot be provoked deliberately; collect whatever occurs) |

Record: cuff clock, icon seen (hand, double hearts, neither), HA status value. Debug logging shows every reading with its status. Re-enable it after each HA restart: `logger.set_level` with `{"custom_components.transtek_bp": "debug"}`.

## 3. Clock setting (protocol decoded; needs a live test)

Decoded from the app code and sniffer captures (README Sections 5 and 7): `0x20` = password XOR challenge (password = MAC reversed, first 4 bytes); `0x02` = little-endian seconds since 2010-01-01 on the local wall clock, which sets the cuff clock. Version 1.1.0 implements both behind an off-by-default **Sync cuff clock** switch.

First live test (after installing 1.1.0):
1. Turn Auto-download on, Sync cuff clock off. Take a reading. The log line `Cuff: clock reads ... (cuff is +N s from host)` shows the drift.
2. Turn Sync cuff clock on and take another reading. Check the cuff display afterwards.
3. Turn it off again if the cuff misbehaves (the echo unlock is the safe default).

Open questions:
- Daylight saving: does the cuff want local wall time year-round? Two June captures looked like UTC-6, not UTC-5.
- Does `0x21` (random broadcast id, pairing only) matter for anything?
- Does the app ever request the cuff's stored history (about 60 readings)? If so, which command? None was seen in the captures so far.

Capture tooling that worked: two nRF52840 sniffers, one per side of the connection. The phone's HCI snoop log is empty on the test phone.

## 4. Ambitious ideas

### 4a. Relay readings into the Hello Heart app with an emulated cuff

Because the cuff delivers each reading once, Home Assistant and the phone app compete for data. One way out: HA downloads from the real cuff, then replays the same readings to the app through an emulated cuff.

Rough design:
- An ESP32 acts as a BLE peripheral. It advertises the cuff's local name and service `0x7809`, sends `a0[MAC]` and an `a1` challenge on `00008a82`, checks the `20` response (password XOR challenge), then indicates 17-byte readings on `00008a91`.
- Whether ESPHome's BLE server component supports indications and a custom MAC has **not been checked**.
- HA hands the ESP32 pending readings over its API; the ESP32 serves them when the app connects.

Known unknowns, in order of how likely they are to kill the idea:
1. Does the app bind a cuff to the account by name, MAC or a cloud-side serial? An emulated device may be rejected.
2. How does the app timestamp readings? If it anchors the last reading to sync time, as the integration does, the cuff clock is now known to be a 32-bit seconds counter, so back-dating is not limited to 18 hours; what matters is how the app uses the challenge clock.
3. Does the app validate the `0x20` exchange? It is now fully known, so an emulated cuff can compute it.

If it works, each stored reading needs a per-destination delivery record, for example `delivered_to: {"hello_heart": "<timestamp>"}`, instead of one boolean. That keeps the model usable for other destinations.

### 4b. Fetch the cuff's own stored history

The cuff keeps about 60 readings with internal timestamps and shows them on its display. If a BLE command exposes them, the integration could backfill readings delivered to the phone app or missed, and cross-check its own timestamps. No command for it has been seen yet.

### 4c. More cuffs

A combined unit (blood pressure plus pulse and SpO2, for example) would need only a new profile; the profile seam in `models.py` / `profiles/` exists for this. A real second model would show which parts of the seam are still hard-coded to this cuff.

## 5. Known quirks

- First connection attempt through a weak scanner can time out; the ranked failover in the coordinator exists for this.
- After every HA restart the integration's log level resets and INFO/DEBUG lines disappear until `logger.set_level` is called again.
- The cuff's displayed date is always wrong (default `2017-01-01`); only the time of day is meaningful, and it drifts.
- Statistics are hourly, so several readings in one hour are averaged. Per-reading history lives in the integration's store and the `transtek_bp_reading` event.

# zewa-uam905hh-ble

An independently reverse-engineered BLE protocol implementation for the **Zewa UAM-905HH** blood pressure monitor (also sold under the "Hello Heart" brand), enabling local, offline retrieval of blood pressure and pulse readings without the official mobile app or cloud account.

This project exists because the official companion app requires a cloud account, and that account access can be lost with no way to recover locally-stored readings from the device itself. This repository documents the device's actual Bluetooth Low Energy protocol and provides a working, minimal Python client.

## License

This project is licensed under the **GNU General Public License v3.0**. See [`LICENSE`](./LICENSE) for the full text.

## AI Collaboration Disclosure

The protocol reverse-engineering, analysis, and code in this repository were developed through an extended collaborative session with **Claude Sonnet 4.6** (Anthropic), working interactively alongside the human author to capture, decode, and test the device's Bluetooth protocol. The Home Assistant integration (`custom_components/transtek_bp/`) was developed in later sessions with Claude (Anthropic) against the real Home Assistant 2026.12 source and tested on the author's own cuff. This is noted here in the interest of transparency about how this project was produced.

## What's in this repository

- **This README** — the full protocol documentation: device behavior, GATT structure, data format, and known limitations.
- [`zewa_listener.py`](./zewa_listener.py) — a working, minimal standalone client that watches for the device, retrieves new readings as they're taken, computes usable timestamps, and logs them locally.
- [`custom_components/transtek_bp/`](./custom_components/transtek_bp/) — a **Home Assistant integration** (domain `transtek_bp`) for this cuff and, by design, other Transtek-based BLE cuffs. See [Home Assistant integration](#home-assistant-integration).
- [`ROADMAP.md`](./ROADMAP.md) — open questions, test plans and ideas that are not done yet.

## Quick start (standalone Python)

```bash
pip install bleak
python3 zewa_listener.py
```

Take a reading on the cuff. The listener will detect the device, connect, retrieve the new reading, and print/log it. Readings are appended to a local JSON Lines file (`zewa_readings.jsonl` by default; override with `--log-file`).

## Home Assistant integration

Requires Home Assistant 2026.12 or newer with the Bluetooth integration. A local adapter or ESPHome Bluetooth proxies both work; proxies in several rooms are used automatically.

**Install (Marketplace, formerly HACS):** add `https://github.com/KL2001/zewa-uam905hh-ble` as a custom repository of type *Integration*, download it, restart Home Assistant, then take a reading. The cuff is discovered automatically and appears under *Settings → Devices & services*. If it is not discovered, use *Add integration → Transtek Bluetooth Blood Pressure Monitor* and pick it from the list of recently seen cuffs.

**What you get**

| Entity | Notes |
|---|---|
| Systolic / Diastolic pressure | mmHg. No device class on purpose, so HA does not convert to inHg for US users. |
| Pulse rate | bpm |
| Measurement status | Raw status byte, see [Status byte](#status-byte-byte-14). |
| Auto-download (switch, config category) | Turn off to let readings accumulate on the cuff or to let the phone app sync. |

- **Trigger:** the cuff's advertisement. There is no polling. After a measurement the cuff is connectable for about 60 seconds; the integration connects, unlocks, collects every pending reading and disconnects.
- **Routing:** every scanner that currently hears the cuff is ranked (last scanner that worked first, then strongest signal) and tried in turn within the window, so a weak local adapter does not block a proxy in the right room.
- **History:** every reading is stored with a host-time timestamp, de-duplicated, and survives restarts. Readings are also imported as hourly long-term statistics. A `transtek_bp_reading` event fires for each new reading.
- **Time:** the cuff's date is meaningless and its clock drifts; only host time is used (see Section 7).

### Supported models

| Model | Status |
|---|---|
| Zewa UAM-905HH / Hello Heart (Transtek 995BT001) | Working, tested |
| Other Transtek BLE cuffs | Not tested. Adding one means a profile file in `profiles/`, a registry entry and a `bluetooth` matcher in `manifest.json`. |

### Important behavior: readings are delivered once

The cuff **does not re-send a reading once it has been delivered** to any client. If the phone app (or anything else) syncs first, Home Assistant never sees those readings, and the reverse. Readings that nobody has downloaded stay on the cuff and arrive together, oldest first, on the next successful session. Use the Auto-download switch deliberately if you also use the phone app.

**Important — read the Device Clock section below before relying on timestamps.** The device has no functioning real-time clock of its own; this client computes timestamps using your computer's clock instead. See Section 7.

---

## 1. Device Identity

| Property | Value |
|---|---|
| Device | Zewa UAM-905HH, sold as "Hello Heart" branded blood pressure monitor |
| BLE MAC Address | `cd:60:35:12:48:a2` (static, did not rotate across capture sessions) |
| Complete Local Name (AD type `0x09`) | `0T995B00165F1017B`-style string (model/serial; trailing segment consistent, leading characters vary slightly between captures) |
| 16-bit Service UUID advertised (AD type `0x03`) | `0x7809` — vendor-specific, not a Bluetooth SIG-assigned standard UUID |
| Manufacturer Data (AD type `0xFF`, short form) | 2 bytes, e.g. `8a d0` — purpose undecoded; present in nearly every routine advertisement, value changes slowly |

The device does **not** implement the Bluetooth SIG standard Blood Pressure Service (`0x1810`) or Blood Pressure Measurement characteristic (`0x2A35`). All identifiers are vendor-specific.

---

## 2. Advertising & Connectability Behavior

- Advertises continuously at a high rate (multiple packets per ~100ms) while idle/connectable.
- **The device goes completely silent on BLE advertising during an active measurement cycle.** Confirmed via sniffer capture: a clean ~43 second gap with zero packets, bounded by normal sub-200ms intervals on both sides — consistent with a full oscillometric cycle (inflate → hold/sample → deflate).
- **The device is only reliably connectable immediately after a fresh measurement completes, for a window of approximately 60 seconds.** This was not obvious initially and caused significant testing friction before being identified. After a measurement, the device stays connectable/awaiting-connection for about 60 seconds, then powers off on its own if no successful read occurred in that window. **If a client successfully connects and retrieves the reading, the device powers off sooner** rather than waiting out the full 60 seconds — confirmed normal end-of-data behavior, not an error condition. The device does **not** appear to remain connectable indefinitely while idle between measurements, despite continuing to advertise. **Practical implication for any client:** the most reliable trigger for a connection attempt is "a new measurement was just completed," not a fixed polling interval — but the ~60 second window is generous enough that connection latency (e.g. when routing through a Home Assistant Bluetooth proxy rather than a direct local adapter connection) should not be a practical concern.
- A separate, larger advertisement (~44-byte AD payload) was observed intermittently, containing high-entropy bytes with no recognizable structure. **This is not the BP reading** — actual reading data only arrives via GATT notification post-connection (Section 5). Purpose unresolved; not required for normal client operation.

## 3. Connection

- Standard BLE connection via `CONNECT_IND`.
- **No bonding/pairing required**, confirmed empirically: both the official app and a bare `bleak`-based client connected and exchanged data with zero SMP (Security Manager Protocol) traffic and no OS-level pairing prompt.
- Standard GATT discovery follows connection.
- CCCD writes enable notifications/indications on the relevant characteristics before data is requested.

## 4. GATT Service / Characteristic Map

Confirmed via direct `bleak` connection (no pairing required):

| Characteristic UUID | Properties | Confirmed Role |
|---|---|---|
| `00008a91` | indicate | **Reading data channel.** Delivers the 17-byte systolic/diastolic/pulse payload (Section 5) in response to the unlock command. |
| `00008a82` | indicate | **Session marker / counter channel.** Sends an `a1 1e f9` + 2-byte payload immediately after connecting, and again (incrementing) during a download — likely a progress counter or session token. Purpose of the exact value not fully decoded. |
| `00008a81` | write | **Command channel.** See Section 5 — the data-retrieval command is written here. |
| `00008a90` | read | Confirmed readable; consistently returns `00 00` in all testing (including immediately after taking new measurements). Purpose undetermined — likely a status/flag field not yet observed in a non-default state. |
| `00008a92` | notify | Subscribable but never observed to send any data in any test. Likely vestigial or reserved. |
| `00002a29`, `00002a24`, `00002a26`, `00002a27`, `00002a25`, `00002a28` (standard Device Information service, `0000180a`) | read | Standard Manufacturer/Model/Firmware/Hardware/Serial/Software strings. Not required for normal operation. |

All vendor-specific UUIDs use the standard `0000xxxx-0000-1000-8000-00805f9b34fb` padding, the conventional Bluetooth base UUID template for 16-bit short UUIDs.

**Note on handle numbers:** raw GATT handle numbers are not stable across sessions for this device. Always reference characteristics by UUID in client code.

## 5. Data Retrieval Procedure

**The device does not push data automatically or passively. A specific command must be written to trigger a reading dump.**

### Confirmed minimal procedure
1. Connect (no bonding required) — ideally right after a fresh measurement, per Section 2.
2. Subscribe to notifications on `00008a91` (required) and `00008a82` (recommended).
3. Wait ~1-2 seconds for the device to send a **challenge marker** on `00008a82` — a 20-byte indication beginning `a1 [b1] [b2] [b3] [b4] 00 00...`
4. Compute the unlock command by **reversing bytes [1:5] of the challenge** and prepending `0x02`:
   ```
   challenge:  a1  b1  b2  b3  b4  00 00 ...
   unlock:     02  b4  b3  b2  b1
   ```
   Example: challenge `a1 1e fd a9 2e 00...` → unlock `02 2e a9 fd 1e`

   The challenge bytes are the **cuff's current clock** (big-endian seconds since 2010-01-01, Section 7). Echoing it back, little-endian, is a valid `0x02` "set time" command that sets the clock to the value it already had, so it unlocks the readings without changing anything.
5. Write the computed 5-byte unlock command to `00008a81`.
6. Reading(s) arrive as notifications on `00008a91` (format: Section 6).
7. The device disconnects on its own shortly after — normal end-of-data behavior. **A download session is a one-shot operation per connection.**

Note: a hardcoded fallback value (`02 af 95 f9 1e`) only works if the cuff clock happens to match. Always derive the unlock from the challenge.

### The full app handshake (decoded)

Command names come from the Hello Heart app's `TranstekDevice` class; the byte layouts were confirmed against sniffer captures. Writes go to `00008a81`, cuff packets arrive on `00008a82`.

| Cmd | Direction | Payload | Meaning |
|---|---|---|---|
| `a0` | cuff → app | `a0` + MAC bytes | PUSH_PASSWORD, a connect notice |
| `a1` | cuff → app | `a1` + 4 bytes big-endian | PUSH_CHALLENGE: the cuff's current clock |
| `20` | app → cuff | `20` + 4 bytes | CHALLENGE_RESPONSE = password XOR challenge bytes. Password = first 4 bytes of the MAC reversed (`CD:60:35:12:48:A2` → `a2 48 12 35`). Verified on every capture. |
| `02` | app → cuff | `02` + 4 bytes little-endian | COMMAND_UTC: seconds since 2010-01-01 00:00 on the phone's local wall clock. **Sets the cuff clock and releases the readings.** |
| `21` | app → cuff | `21` + 4 random bytes | BROADCAST_ID, pairing only; not needed for reading |
| `51` | app → cuff | `51` + 14 zero bytes | USER_INFO (zeros) |
| `22` | app → cuff | `22` | DISCONNECT |

Order seen in an app session (about 2.7 s): enable indications, `a1` challenge, `20` response, read the Device Information strings, `02` time, `51`; the cuff then ends the link itself.

Device Information: manufacturer `Transtek`, model `995BT001`, serial `A248123560CD` (the MAC reversed, in hex).

### What's NOT needed for reading retrieval (but appears in the full app sequence)

The original captured app session sent multiple writes to `00008a81`. Extensive isolated testing established the following:

| Write | Payload | Result |
|---|---|---|
| `0x21` (first) | 5 bytes, session-specific | Only appears in some sessions. Purpose undetermined. |
| `0x20` | 5 bytes, first byte always `0xbc`, remaining 4 bytes session-specific | Appears in every app session. **Confirmed required for clock-setting** — the device clock is set correctly when the full app write sequence runs, but not when a minimal client omits this write. Payload encoding not decoded (see Section 7). |
| Unlock `0x02...` | Derived from challenge (see above) | **The only write needed for reading retrieval.** |
| `0x51 00...` (16 bytes) | All zeros body | Survives without disconnecting. Triggers a second marker on `00008a82`. Purpose otherwise undetermined. Not needed for reading retrieval. |
| `0x22` | 1 byte | Disconnects the device **when sent by a minimal client**. However, in the full app sequence, the device remains connected after `0x22` and accepts further writes — the app's preceding write sequence (`0x20`, `0x21`) appears to put the device in a different mode. This difference has not been fully resolved. |
| `0x20` (repeated) | Same as above | Sent by the app after `0x22` in the same connection, further suggesting the device did not disconnect from `0x22` in the app's context. |

**A minimal client for reading retrieval only needs the unlock command (derived from the challenge).** The `0x20`/`0x21` writes are required to set the device's clock, but their payload encoding is not currently understood — see Section 7.

## 6. Reading Payload Format

Characteristic `00008a91`, ATT opcode `0x1d` (Handle Value Notification). 17-byte payload, little-endian fields:

| Byte offset | Field | Encoding | Notes |
|---|---|---|---|
| `0` | Record marker | `0x1e` | The only confirmed-constant structural byte. (Earlier testing assumed bytes 9–10 were also fixed constants `0xf9`/`0x1e` — this was disproven after a full device reset produced valid readings with different values there. Decoders should rely only on byte 0 plus plausibility range-checks on the numeric fields, not a fixed bytes-9–10 check.) |
| `1–2` | **Systolic pressure** | uint16 LE | |
| `3–4` | **Diastolic pressure** | uint16 LE | |
| `5–6` | Mean Arterial Pressure (inferred) | uint16 LE | Plausible given physiological range; not independently verified against a ground-truth MAP value |
| `7–10` | **Cuff clock at measurement** | uint32 LE | Seconds since 2010-01-01 00:00 on the cuff's own wall clock. Decoded values land exactly on the minute. (Earlier versions of this document read bytes 7–8 as a 16-bit "relative seconds" counter and bytes 9–10 as a "device state" indicator; those were the low and high halves of this one value. The 16-bit truncation wraps every 18.2 h, which explained the odd jumps seen before.) |
| `11–12` | **Pulse rate** | uint16 LE | |
| `13` | Fixed | `0x01` | Constant across all observed samples |
| `14` | **Status flags** | bitfield | `0` normal; bit 2 = irregular heartbeat, bit 0 = movement. See below. |
| `15–16` | Padding | `00 00` | Constant across all observed samples |

### Decoding recommendation
```python
def try_parse_reading(data: bytes):
    if len(data) != 17 or data[0] != 0x1E:
        return None
    systolic = int.from_bytes(data[1:3], "little")
    diastolic = int.from_bytes(data[3:5], "little")
    pulse = int.from_bytes(data[11:13], "little")
    cuff_seconds = int.from_bytes(data[7:11], "little")   # since 2010-01-01
    # Plausibility guard
    if not (50 <= systolic <= 250): return None
    if not (30 <= diastolic <= 200): return None
    if not (30 <= pulse <= 220): return None
    return {"systolic": systolic, "diastolic": diastolic, "pulse": pulse,
            "cuff_seconds": cuff_seconds, "status": data[14]}
```

### Status byte (byte 14)

Observed values so far: `0` (most readings), `1` and `4` (one reading each). They are different single bits, so this is a bitfield of independent conditions, not an error code. It is not related to pulse or pressure level (the highest pulses recorded, 101 and 102 bpm, were status `0`).

The cuff's display manual lists two measurement warnings that match: **"Shocking reminder"** (hand with motion lines: movement during the measurement makes the result inaccurate) and **"Irregular heartbeat"** (two overlapping hearts). A reading that showed the overlapping-hearts icon had status `4`.

| Bit | Value | Meaning | Confidence |
|---|---|---|---|
| 2 | `0x04` | Irregular heartbeat detected | **Confirmed** (two readings, both showed the hearts icon) |
| 0 | `0x01` | Movement / "shocking reminder" | Inferred by elimination, **not yet confirmed** |

Bits 1 and 3–7 have not been seen. Treat the meanings as provisional until the test plan in `ROADMAP.md` has been run.

### Delivery and batching (confirmed)

- A reading is delivered **once**; the cuff does not re-send it. Undelivered readings accumulate (the cuff keeps up to about 60 in its own memory) and are sent as one batch, oldest first, in the next successful session.
- The last reading in a batch is the newest. Timestamps derived as in Section 7 match the cuff's own clock to the second.
- The cuff is silent for about 43 s while measuring, is connectable for about 60 s afterwards, and powers off sooner after a successful read.
- The cuff's own on-screen memory shows its stored readings with its internal (unreliable) date, e.g. `2017-01-01` with a plausible time. Whether any BLE command exposes that stored history is unknown.

This format has been validated against well over a dozen independently-verified readings (matched to ground truth values noted at time of measurement) across multiple people, multiple sessions, and one full device reset, with zero decode errors using the above logic.

## 7. Device Clock and Timestamps

**The cuff keeps a real clock while powered, reports it in every session, and the phone app sets it. A client can get exact timestamps from the host clock and the cuff's own numbers, even when the cuff clock is wrong.**

### Facts

- **Epoch and scale.** Cuff time is seconds since 2010-01-01 00:00 on a local wall clock (the app computes it as the moment's difference from `utc([2010,0,1])` plus the phone's UTC offset). Readings carry it in bytes 7–10; the challenge carries "now" in the same unit (big-endian).
- **No battery-backed clock.** After a full power drain the cuff shows its default `2017-01-01 12:00 AM`. It keeps that date until something sets it, which is why its on-screen history can show 2017.
- **The app sets the clock every session** with `02` + local time (Section 5). A client that only echoes the challenge never changes it.
- **Daylight saving.** The app formula uses the phone's local offset, so a DST-aware wall clock is expected. Two June captures lined up with UTC−6 and showed no one-hour shift, which is unexplained and unverified.

### Recommended timestamp method

Record the host time when the challenge arrives, then for each reading:

```
age        = challenge_clock - reading.cuff_seconds
timestamp  = host_time_at_challenge - age
```

Only differences are used, so a wrong cuff clock does not matter. Accuracy is about a second (the cuff stamps readings to the minute; the challenge arrives about 1–2 s after connecting). Example: challenge clock 20:51:22 and reading stamp 20:51:00 means the reading was taken 22 s before the session.

If the clock was changed by the app after a reading was taken, that reading's stamp can be later than the challenge clock. Its true age is unknowable; use the session time and flag it.

### Setting the cuff clock (optional)

Send `20` + (password XOR challenge), then `02` + little-endian seconds since 2010-01-01 of the host's local wall clock. The Home Assistant integration offers this as an off-by-default "Sync cuff clock" switch.

### Things that did not work

- The phone's Bluetooth HCI snoop log is empty on the test phone (OnePlus, ColorOS 13): its `BT_HCI_*.cfa` files are header-only. A two-dongle nRF52840 sniffer, one per side of the connection, captured the sessions instead.

---

## 8. Open Questions (Non-Blocking for Reading Retrieval)

These remain unresolved but do not affect normal reading retrieval:

1. **The ~44-byte high-entropy advertisement payload** (Section 2) — purpose unknown.
2. **`00008a90`** consistently reads `00 00` — purpose unknown.
3. **`00008a92`** never observed to send any data — likely vestigial.
4. ~~The `0x20` write payload~~ — **solved**: password XOR challenge (Section 5).
5. **The `0x21` write** — only appears in some app sessions, before the `0x20` write. Purpose undetermined; may be related to user account state or session initialization.
6. **Why `0x22` does not disconnect the device in the app's full write sequence** — when a minimal client sends it, the device disconnects immediately. In the full app sequence (after `0x20`/`0x21`/unlock/`0x51`), it does not. The preceding writes appear to change the device's mode, but the specific mechanism is not understood.
7. **Bytes 5–6 (inferred MAP)** — not independently verified.
8. ~~The challenge prefix~~ — **solved**: it is just the high bytes of the cuff clock.
9. **Status bit 0** (movement): reproduce a "shocking reminder" reading to confirm. Bit 2 is confirmed.
10. **Whether any BLE command returns the cuff's stored history** (about 60 readings with internal timestamps), as opposed to only undelivered readings.
11. **Whether the phone app can be fed readings from an emulated cuff** (see `ROADMAP.md`).

---

## 9. Tooling Notes (for reproducing this work)

- Captured using a genuine Nordic Semiconductor nRF52840 Dongle (PCA10059) flashed with the official `nrfutil ble-sniffer` firmware (`sniffer_nrf52840dongle_nrf52840_4.1.1`), via `nrfutil device program --firmware <pkg.zip>`.
- Capture command: `nrfutil ble-sniffer sniff --port /dev/ttyACM0 --follow cd:60:35:12:48:a2 --output-pcap-file <file>.pcap`
- Wireshark's `btcommon.eir_ad.entry.*` field extraction was inconsistent across different advertisement entry types for this device. **Raw hex dump (`tshark -x`) was the most reliable extraction method.**
- GATT/ATT traffic extracted via `tshark -Y "btatt" -T fields -e frame.time_relative -e btatt.opcode -e btatt.handle -e btatt.value`.
- Client implementation and testing used Python's `bleak` library (`pip install bleak`), which talks to the host's Bluetooth adapter via BlueZ on Linux.

# zewa-uam905hh-ble

An independently reverse-engineered BLE protocol implementation for the **Zewa UAM-905HH** blood pressure monitor (also sold under the "Hello Heart" brand), enabling local, offline retrieval of blood pressure and pulse readings without the official mobile app or cloud account.

This project exists because the official companion app requires a cloud account, and that account access can be lost with no way to recover locally-stored readings from the device itself. This repository documents the device's actual Bluetooth Low Energy protocol and provides a working, minimal Python client.

## License

This project is licensed under the **GNU General Public License v3.0**. See [`LICENSE`](./LICENSE) for the full text.

## AI Collaboration Disclosure

The protocol reverse-engineering, analysis, and code in this repository were developed through an extended collaborative session with **Claude Sonnet 4.6** (Anthropic), working interactively alongside the human author to capture, decode, and test the device's Bluetooth protocol. This is noted here in the interest of transparency about how this project was produced.

## What's in this repository

- **This README** — the full protocol documentation: device behavior, GATT structure, data format, and known limitations.
- [`zewa_listener.py`](./zewa_listener.py) — a working, minimal client that watches for the device, retrieves new readings as they're taken, computes usable timestamps, and logs them locally.

## Quick start

```bash
pip install bleak
python3 zewa_listener.py
```

Take a reading on the cuff. The listener will detect the device, connect, retrieve the new reading, and print/log it. Readings are appended to a local JSON Lines file (`zewa_readings.jsonl` by default; override with `--log-file`).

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
5. Write the computed 5-byte unlock command to `00008a81`.
6. Reading(s) arrive as notifications on `00008a91` (format: Section 6).
7. The device disconnects on its own shortly after — normal end-of-data behavior. **A download session is a one-shot operation per connection.**

Note: a hardcoded fallback value (`02 af 95 f9 1e`) works in some sessions by coincidence but is not reliable across different sessions. Always derive the unlock from the challenge.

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
| `7–8` | Relative timestamp (seconds) | uint16 LE | Reliable for ordering/spacing readings *within* one session only. **Not reliable as an absolute timestamp** — see Section 7. |
| `9–10` | Variable (was previously assumed fixed) | 2 bytes | Values observed: `f9 1e` (most sessions), `2b 0d` (post-reset session). Not understood; does not appear to affect decoding correctness when ignored. |
| `11–12` | **Pulse rate** | uint16 LE | |
| `13–16` | Fixed flags/padding | `01 00 00 00` | Constant across all observed samples |

### Decoding recommendation
```python
def try_parse_reading(data: bytes):
    if len(data) != 17 or data[0] != 0x1E:
        return None
    systolic = int.from_bytes(data[1:3], "little")
    diastolic = int.from_bytes(data[3:5], "little")
    pulse = int.from_bytes(data[11:13], "little")
    relative_seconds = int.from_bytes(data[7:9], "little")
    # Plausibility guard, since bytes 9-10 are no longer trusted as a fixed check
    if not (50 <= systolic <= 250): return None
    if not (30 <= diastolic <= 200): return None
    if not (30 <= pulse <= 220): return None
    return {"systolic": systolic, "diastolic": diastolic, "pulse": pulse,
            "relative_seconds": relative_seconds}
```

This format has been validated against well over a dozen independently-verified readings (matched to ground truth values noted at time of measurement) across multiple people, multiple sessions, and one full device reset, with zero decode errors using the above logic.

## 7. Device Clock: Confirmed Unreliable Without App — Use Host Time Instead

**Bottom line: the device has no usable clock of its own without the original app. Any standalone client must timestamp readings using the host computer's clock at time of retrieval.**

This was thoroughly investigated. The findings are conclusive enough to stop further analytical work without better capture tooling.

### What is confirmed

- **No RTC battery backup.** A full battery-drain test (batteries removed, power button held to discharge capacitors) reset the device's displayed date/time to the factory default `2017-01-01 12:00 AM`, confirming no persistent real-time clock survives power loss.
- **`relative_seconds` (Section 6, bytes 7–8) is reliable for relative spacing within one session only.** Two readings taken N seconds apart in the same session consistently show a `relative_seconds` delta of exactly N. This does not hold across sessions or power cycles.
- **Bytes [9:11] of the reading payload reflect device internal state,** not a fixed protocol constant. Observed values: `f9 1e` (prior valid sessions), `fd 1e` (different state), `2b 0d` (post battery-reset). The challenge marker prefix on `00008a82` tracks the same state (`a1 1e f9`, `a1 1e fd`, `a1 0d 2b`).
- **The official app does set the clock correctly** — confirmed via repeated testing. After a battery reset, a single app sync restores the correct date and time.
- **A minimal client (sending only the unlock command) does NOT set the clock** — confirmed by running the listener script through many sessions with no effect on the device's displayed time.
- **Write `0x20` (first byte always `0xbc`, remaining 4 bytes session-specific) is required for clock-setting.** The app sends this write in every session. Its payload encoding was extensively investigated but not decoded — it does not match any obvious timestamp encoding (unix timestamp, seconds since 2017-01-01, or any epoch/timezone combination tried). It likely involves server-side state from the Hello Heart/Transtek cloud backend, making it opaque from BLE captures alone.
- **Write `0x51 00...` (all zeros body) is NOT the clock-set command.** Confirmed: the body is all zeros in every captured session, it cannot be encoding a time value.
- **Write `0x22` behaves differently in the app's context than when sent by a minimal client.** When a minimal client sends `0x22`, the device disconnects immediately. When the app sends `0x22` (after the full `0x20`/`0x21`/unlock/`0x51` sequence), the device stays connected — evidenced by a second `0x20` write appearing 59ms later in the same connection (too fast for a full reconnect). This suggests the earlier writes change the device's operating mode before `0x22` is interpreted.

### Why the payload encoding is unknown

Multiple BLE captures were attempted to observe the full app write sequence including `0x20`. The single-dongle nRF52840 sniffer reliably missed the app's CONNECT_IND in most attempts, following either a different device or nothing. The captures that did contain app sessions showed the `0x20` payload varying per session in a way that resists all tested decoding approaches. A two-dongle capture with better channel coverage would be required to reliably capture enough (payload, real-time) pairs to determine the encoding.

### Recommended approach for any client implementation

1. Use the **host computer's clock** at the moment of reading retrieval as the authoritative timestamp.
2. For batches of readings from one download: anchor the **last received reading** to host time, back-calculate earlier readings using `relative_seconds` deltas.
3. Flag any batch where `relative_seconds` is not monotonically increasing (see Section 5).
4. Do not use the device's own displayed clock or `relative_seconds` as an absolute timestamp across different sessions.

---

## 8. Open Questions (Non-Blocking for Reading Retrieval)

These remain unresolved but do not affect normal reading retrieval:

1. **The ~44-byte high-entropy advertisement payload** (Section 2) — purpose unknown.
2. **`00008a90`** consistently reads `00 00` — purpose unknown.
3. **`00008a92`** never observed to send any data — likely vestigial.
4. **The `0x20` write payload encoding** — required for clock-setting but not decoded. First byte is always `0xbc`; remaining 4 bytes vary per session in a way that resists all tested timestamp-encoding approaches. Likely involves server-side state from the Hello Heart/Transtek cloud backend. A two-dongle BLE capture with better channel coverage would be required to collect enough confirmed (payload, real-time) pairs for further analysis.
5. **The `0x21` write** — only appears in some app sessions, before the `0x20` write. Purpose undetermined; may be related to user account state or session initialization.
6. **Why `0x22` does not disconnect the device in the app's full write sequence** — when a minimal client sends it, the device disconnects immediately. In the full app sequence (after `0x20`/`0x21`/unlock/`0x51`), it does not. The preceding writes appear to change the device's mode, but the specific mechanism is not understood.
7. **Bytes 5–6 (inferred MAP)** and **bytes 9–10** of the reading payload (Section 6) — not fully decoded, though they don't block correct decoding of the fields that matter.
8. **The `a1 1e f9 / a1 1e fd / a1 0d 2b` challenge marker prefix** (Section 4, `00008a82`) — these appear to track device internal state (post-reset vs prior valid session), but the exact state machine is not mapped.

---

## 9. Tooling Notes (for reproducing this work)

- Captured using a genuine Nordic Semiconductor nRF52840 Dongle (PCA10059) flashed with the official `nrfutil ble-sniffer` firmware (`sniffer_nrf52840dongle_nrf52840_4.1.1`), via `nrfutil device program --firmware <pkg.zip>`.
- Capture command: `nrfutil ble-sniffer sniff --port /dev/ttyACM0 --follow cd:60:35:12:48:a2 --output-pcap-file <file>.pcap`
- Wireshark's `btcommon.eir_ad.entry.*` field extraction was inconsistent across different advertisement entry types for this device. **Raw hex dump (`tshark -x`) was the most reliable extraction method.**
- GATT/ATT traffic extracted via `tshark -Y "btatt" -T fields -e frame.time_relative -e btatt.opcode -e btatt.handle -e btatt.value`.
- Client implementation and testing used Python's `bleak` library (`pip install bleak`), which talks to the host's Bluetooth adapter via BlueZ on Linux.

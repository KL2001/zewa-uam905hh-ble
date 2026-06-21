# zewa-uam905hh-ble

An independently reverse-engineered BLE protocol implementation for the **Zewa UAM-905HH** blood pressure monitor (also sold under the "Hello Heart" brand), enabling local, offline retrieval of blood pressure and pulse readings without the official mobile app or cloud account.

This project exists because the official companion app requires a cloud account, and that account access can be lost due to contracts with no way to recover locally-stored readings from the device itself. This repository documents the device's actual Bluetooth Low Energy protocol and provides a working, minimal Python client.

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
2. Subscribe to notifications on `00008a91` (required) and `00008a82` (recommended, for visibility into session state).
3. Write the fixed command `02 af 95 f9 1e` to `00008a81`.
4. Reading(s) arrive as notifications on `00008a91` (format: Section 6).
5. The device disconnects on its own shortly after — this is normal end-of-data behavior, not a rejection. **A download session is a one-shot operation per connection**; reconnect for further data.

### What's NOT needed (despite appearing in the original app capture)
The original captured app session sent four sequential writes to `00008a81`. Each was isolated and individually tested:

| Write | Payload | Result |
|---|---|---|
| #1 | `20bcb1879a` | **Reliably and immediately disconnects the device** (consistent ~1.1s drop, reproduced across many independent tests in multiple contexts). Almost certainly session-specific (e.g. tied to app-side state at original capture time) and not a generically replayable command. **Not needed for a minimal client.** |
| #2 | `02af95f91e` | **Confirmed: this is the only command needed.** Triggers the reading dump on its own. |
| #3 | `51 00 00 ... 00` (16 bytes) | Survives without disconnecting (the only write besides #2 that does). Triggers a second marker packet on `00008a82` with an incrementing trailing value. No further effect identified — see Section 7 for the extensive (and ultimately conclusive) investigation into whether this sets the device's clock. **Not needed for reading retrieval.** |
| #4 | `22` | Same instant-disconnect behavior as write #1. **Not needed.** |

**A minimal, working client only ever needs to send write #2.**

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

## 7. Device Clock: Confirmed Unreliable — Use Host Time Instead

**Bottom line: the device has no usable clock of its own. Any client must timestamp readings using the host computer's clock at time of retrieval, never the device's own clock or the `relative_seconds` field as an absolute value.**

This was thoroughly investigated; the findings below are conclusive enough to stop further work on it.

- **No RTC battery backup.** A full battery-drain test reset the device's displayed date/time to the factory default `2017-01-01 12:00 AM`, confirming no persistent real-time clock survives power loss.
- **`relative_seconds` (Section 6, bytes 7–8) is reliable only for relative spacing within a single session.** Repeatedly confirmed: two readings taken N seconds apart in the same session show a `relative_seconds` delta of exactly N. This holds whether N is small (under a minute) or larger (multiple minutes).
- **Across separate sessions, both `relative_seconds` and the device's own on-screen clock are unreliable and can move backward.** Observed offsets from real time varied unpredictably between sessions (ranging from under an hour to many hours), and the device's displayed time was repeatedly seen to revert to earlier (stale) values after taking new measurements, rather than advancing.
- **Root cause, confirmed:** the device's "clock" reflects a value last set by the official app during an actual sync, with no ability to update itself afterward. Once app access was lost, the value became permanently stale, and (per repeated direct observation) **simply starting a new measurement was sufficient to revert the displayed time backward** to an old, previously-set value — conclusively ruling out any live or self-correcting clock, and confirming the app is the sole source of correct time.
- **Write #3 (`51 00 00...`) was investigated as a candidate clock-set command** without conclusive success — it produces *some* device-side effect (an incrementing marker packet) but no observed change to the displayed clock in any isolated test. It was not possible to test it immediately following a real data download (the connection does not survive long enough afterward), so a clock-set effect specifically in that context could not be fully ruled out. Given the cost of further investigation versus the value of the workaround below, this was not pursued further.

### Recommended approach for any client implementation
For a batch of readings retrieved in one download:
1. Treat the **last reading received** (arrival order) as "now" and anchor its timestamp to the host computer's clock time at the moment it's received.
2. For every other reading in the same batch, compute its real timestamp as `anchor_time - (anchor_relative_seconds - this_relative_seconds)`.
3. **Check that `relative_seconds` is non-decreasing across the batch in arrival order.** If a later-arriving reading has an equal or lower `relative_seconds` than an earlier one, flag it — the computed timestamp for affected readings should be treated as unreliable.
4. Never use the device's own displayed clock or `relative_seconds` as an absolute timestamp across different download sessions.

---

## 8. Open Questions (Minor, Non-Blocking)

These remain unresolved but do not affect normal client operation:

1. **The ~44-byte high-entropy advertisement payload** (Section 2) — purpose unknown, not required for reading retrieval.
2. **`00008a90`** consistently reads `00 00` — never observed in a different state. Purpose unknown.
3. **`00008a92`** never observed to send any data — likely vestigial.
4. **Write #3's exact purpose** — produces a side effect (incrementing marker) but no confirmed practical function. See Section 7 for the extensive clock-related investigation.
5. **Bytes 5–6 (inferred MAP)** and **bytes 9–10** of the reading payload (Section 6) are not fully understood, though they don't block correct decoding of the fields that matter.
6. **The `a1 1e f9` marker's exact meaning** (Section 4, characteristic `00008a82`) — clearly session-related (changes per connection, increments during downloads) but not fully decoded.

---

## 9. Tooling Notes (for reproducing this work)

- Captured using a genuine Nordic Semiconductor nRF52840 Dongle (PCA10059) flashed with the official `nrfutil ble-sniffer` firmware (`sniffer_nrf52840dongle_nrf52840_4.1.1`), via `nrfutil device program --firmware <pkg.zip>`.
- Capture command: `nrfutil ble-sniffer sniff --port /dev/ttyACM0 --follow cd:60:35:12:48:a2 --output-pcap-file <file>.pcap`
- Wireshark's `btcommon.eir_ad.entry.*` field extraction was inconsistent across different advertisement entry types for this device. **Raw hex dump (`tshark -x`) was the most reliable extraction method.**
- GATT/ATT traffic extracted via `tshark -Y "btatt" -T fields -e frame.time_relative -e btatt.opcode -e btatt.handle -e btatt.value`.
- Client implementation and testing used Python's `bleak` library (`pip install bleak`), which talks to the host's Bluetooth adapter via BlueZ on Linux.

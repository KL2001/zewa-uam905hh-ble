#!/usr/bin/env python3
"""
Zewa UAM-905HH continuous listener.

Continuously scans for the device. The moment it's seen advertising, it
attempts to connect and download any new reading(s) - per the protocol
doc, the device is only reliably connectable right after a fresh
measurement completes, so this is a more direct trigger than trying to
infer "measurement just finished" from advertising gap patterns (an
earlier approach that proved unreliable in practice - a connect attempt
right after detection is simpler and catches the actual connectable
window directly).

If a connection attempt finds nothing new (device wasn't actually
connectable yet, or had nothing new to report), it briefly pauses and
goes back to watching, so the device's next real connectable window
(after the next measurement) gets picked up correctly.

Real timestamps are computed and readings are logged to a JSON Lines
file and printed to the console. Runs indefinitely.

See zewa_uam905hh_ble_protocol.md for the full protocol reference this
implementation is based on.

Usage:
    python3 zewa_listener.py [--log-file PATH]

Press Ctrl+C to stop.

Requires:
    pip install bleak --break-system-packages
"""

import asyncio
import struct
import json
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from bleak import BleakClient, BleakScanner

DEVICE_ADDRESS = "CD:60:35:12:48:A2"

CHAR_READING = "00008a91-0000-1000-8000-00805f9b34fb"
CHAR_MARKER = "00008a82-0000-1000-8000-00805f9b34fb"
CHAR_WRITE = "00008a81-0000-1000-8000-00805f9b34fb"

# The unlock command is NOT a fixed value -- it is derived from the challenge
# marker sent by the device on 00008a82 immediately after connecting.
#
# Protocol (confirmed via multi-session BLE capture analysis):
#   Device sends challenge on 00008a82: a1 [b1] [b2] [b3] [b4] 00...
#   Client must respond with:          02 [b4] [b3] [b2] [b1]
#   i.e. bytes [1:5] of the challenge are reversed and prefixed with 0x02.
#
# Note: there is one unresolved variant where the last byte of the unlock
# is +1 vs the exact reversal (observed in one session, possibly a sequence
# counter). The core byte-reversal formula holds in all other sessions.
#
# Historical note: this codebase previously used a hardcoded 02af95f91e
# which worked by coincidence (it matched a prior session's challenge
# response). This has been replaced with the proper per-session derivation.
UNLOCK_COMMAND_FALLBACK = bytes.fromhex("02af95f91e")  # kept as fallback only


def compute_unlock_command(challenge_marker: bytes) -> bytes:
    """
    Derive the unlock command from the challenge marker received on 00008a82.
    challenge_marker should be the full 20-byte payload: a1 b1 b2 b3 b4 00...
    Returns the 5-byte unlock command to write to 00008a81.
    """
    if len(challenge_marker) < 5 or challenge_marker[0] != 0xa1:
        return UNLOCK_COMMAND_FALLBACK
    b1, b2, b3, b4 = challenge_marker[1], challenge_marker[2], challenge_marker[3], challenge_marker[4]
    return bytes([0x02, b4, b3, b2, b1])

READING_MARKER_BYTE = 0x1E
READING_LENGTH = 17

DEFAULT_LOG_FILE = "zewa_readings.jsonl"


def try_parse_reading(data: bytes):
    if len(data) != READING_LENGTH or data[0] != READING_MARKER_BYTE:
        return None
    systolic = struct.unpack_from("<H", data, 1)[0]
    diastolic = struct.unpack_from("<H", data, 3)[0]
    pulse = struct.unpack_from("<H", data, 11)[0]
    relative_seconds = struct.unpack_from("<H", data, 7)[0]
    if not (50 <= systolic <= 250):
        return None
    if not (30 <= diastolic <= 200):
        return None
    if not (30 <= pulse <= 220):
        return None
    return {
        "systolic": systolic,
        "diastolic": diastolic,
        "pulse": pulse,
        "relative_seconds": relative_seconds,
    }


def compute_timestamps(batch):
    """
    batch: list of dicts with 'receipt_time' (datetime) and 'relative_seconds',
    in arrival order. Returns (results, warnings) per the protocol doc's
    Section 7 recommended approach: anchor the LAST-arrived reading to the
    host computer's clock, back-calculate the rest from relative_seconds
    deltas, and flag any non-monotonic ordering.
    """
    if not batch:
        return [], []

    anchor = batch[-1]
    anchor_time = anchor["receipt_time"]
    anchor_rel = anchor["relative_seconds"]

    warnings = []
    for i in range(1, len(batch)):
        prev_rel = batch[i - 1]["relative_seconds"]
        curr_rel = batch[i]["relative_seconds"]
        if curr_rel < prev_rel:
            warnings.append(f"Reading #{i+1} arrived after #{i} but has a lower "
                             f"relative_seconds ({curr_rel} < {prev_rel}) - timestamp unreliable.")
        elif curr_rel == prev_rel:
            warnings.append(f"Reading #{i+1} and #{i} have identical relative_seconds ({curr_rel}).")

    results = []
    for r in batch:
        delta = anchor_rel - r["relative_seconds"]
        computed_time = anchor_time - timedelta(seconds=delta)
        results.append({**r, "timestamp": computed_time})

    return results, warnings


def log_reading(log_path: Path, entry: dict):
    with open(log_path, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def print_reading(timestamp: datetime, systolic: int, diastolic: int, pulse: int):
    print(f"{timestamp.strftime('%Y-%m-%d %H:%M')}   {systolic} / {diastolic}  P {pulse}")


async def download_batch():
    """
    Connect, subscribe, capture the challenge marker, compute and send the
    correct unlock command, collect whatever readings arrive, return them
    with receipt timestamps in arrival order.
    """
    batch = []
    challenge_marker = None

    def reading_handler(sender, data: bytes):
        parsed = try_parse_reading(data)
        if parsed:
            batch.append({**parsed, "receipt_time": datetime.now()})

    def marker_handler(sender, data: bytes):
        nonlocal challenge_marker
        if len(data) >= 5 and data[0] == 0xa1:
            challenge_marker = data

    device = await BleakScanner.find_device_by_address(DEVICE_ADDRESS, timeout=10.0)
    if device is None:
        return []

    try:
        async with BleakClient(device) as client:
            try:
                await client.start_notify(CHAR_READING, reading_handler)
            except Exception:
                return []
            try:
                await client.start_notify(CHAR_MARKER, marker_handler)
            except Exception:
                pass

            # Wait briefly for the challenge marker to arrive
            await asyncio.sleep(1.5)
            if not client.is_connected:
                return batch

            # Compute the unlock command from the received challenge, or fall back
            unlock_cmd = compute_unlock_command(challenge_marker) if challenge_marker else UNLOCK_COMMAND_FALLBACK
            if challenge_marker:
                print(f"  [challenge: {challenge_marker[:5].hex()} -> unlock: {unlock_cmd.hex()}]")
            else:
                print(f"  [no challenge received, using fallback: {unlock_cmd.hex()}]")

            try:
                await client.write_gatt_char(CHAR_WRITE, unlock_cmd, response=True)
            except Exception:
                return batch

            for _ in range(8):
                await asyncio.sleep(1)
                if not client.is_connected:
                    break
    except Exception:
        pass

    return batch


async def watch_for_device():
    """
    Continuously scan for the device and return as soon as it's seen
    advertising at all. Per the protocol doc, the device is only reliably
    connectable right after a fresh measurement completes, so simply
    attempting a connection the moment it's detected is more direct and
    reliable than trying to infer "measurement just finished" from a
    gone-quiet/reappeared pattern.
    """
    seen = asyncio.Event()

    def detection_callback(device, advertisement_data):
        if device.address.upper() == DEVICE_ADDRESS.upper():
            seen.set()

    scanner = BleakScanner(detection_callback)
    await scanner.start()
    try:
        await seen.wait()
    finally:
        await scanner.stop()


async def main():
    parser = argparse.ArgumentParser(description="Zewa UAM-905HH continuous listener")
    parser.add_argument("--log-file", type=str, default=DEFAULT_LOG_FILE,
                         help=f"Path to JSON Lines log file (default: {DEFAULT_LOG_FILE})")
    args = parser.parse_args()
    log_path = Path(args.log_file)

    print(f"Zewa UAM-905HH listener starting.")
    print(f"Watching for device {DEVICE_ADDRESS}")
    print(f"Logging to: {log_path.resolve()}")
    print()
    print(f"{'Timestamp':<19}  {'BP':<10} {'Pulse'}")
    print("-" * 40)

    while True:
        try:
            await watch_for_device()
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"Scanner error: {e} - retrying in 5s...")
            await asyncio.sleep(5)
            continue

        batch = await download_batch()
        if not batch:
            # Device was seen but either wasn't actually connectable yet
            # (mid-measurement), or had nothing new to report. Brief pause
            # before going back to watching, so we don't spin too tightly.
            await asyncio.sleep(2)
            continue

        results, warnings = compute_timestamps(batch)

        for w in warnings:
            print(f"  WARNING: {w}")

        for r in results:
            print_reading(r["timestamp"], r["systolic"], r["diastolic"], r["pulse"])
            log_reading(log_path, {
                "timestamp": r["timestamp"].isoformat(),
                "systolic": r["systolic"],
                "diastolic": r["diastolic"],
                "pulse": r["pulse"],
                "relative_seconds": r["relative_seconds"],
            })


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped.")

#!/usr/bin/env python3
"""
APRX Beacon Exec Script
Compatible with APRX 'beacon exec' format.
Outputs a single APRS-formatted info field with a running counter,
countdown to Hamvention, and current date/time.

APRX expects the script to print exactly one line to stdout and exit 0.
The exec script outputs only the raw APRS information field.  Per the
APRX specification the AX.25 VIA/digipeater path is NOT part of the
exec output — it is set via the 'via' keyword on the beacon line in
aprx.conf.  Set VIA_PATH below; run with --show-config to print the
correct aprx.conf <beacon> block for your current settings.

Usage:
    python3 aprx_beacon.py            # normal beacon call from aprx
    python3 aprx_beacon.py --show-config  # print aprx.conf snippet
"""

import sys
import os
from datetime import datetime, timezone

# --- Configuration ---
COUNTER_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".beacon_counter")
CALLSIGN    = "NOCALL"    # Change to your callsign
SSID        = "-10"      # Change to your SSID (use "" for no SSID)
SYMBOL_TABLE = "#"       # Overlay/alternate table
SYMBOL_CODE  = "#"       # Diamond symbol
LAT          = "3821.90N"  # APRS latitude  (DDMM.mmN/S)
LON          = "08145.30W"  # APRS longitude (DDDMM.mmE/W)
COMMENT_PREFIX = "Countdown to Hamvention"
HAMVENTION_DATE = datetime(2026, 5, 16, tzinfo=timezone.utc)  # Hamvention opening day

# VIA path for the AX.25 digipeater path (WIDEn-N paradigm).
# Per APRX spec, this value belongs in the 'via' keyword of the aprx.conf
# <beacon> block — NOT in the exec script output.  It is stored here so
# that --show-config can generate the correct aprx.conf snippet for you.
# Recommended values:
#   "WIDE1-1,WIDE2-1"  – mobile / portable (most common)
#   "WIDE2-1"          – fixed home station with good RF coverage
#   "WIDE2-2"          – fixed station in a rural / low-coverage area
#   ""                 – no digipeating (direct / igate-only)
VIA_PATH = "WIDE1-1,WIDE2-1"
# ---------------------


def show_config() -> None:
    """Print the aprx.conf <beacon> block derived from current settings."""
    script_path = os.path.abspath(__file__)
    via_line = f"    beacon via {VIA_PATH} exec {script_path}" if VIA_PATH else \
               f"    beacon exec {script_path}"
    print(f"""
# --- aprx.conf <beacon> block for {CALLSIGN}{SSID} ---
# Place this inside your <beacon> section in /etc/aprx.conf
#
# NOTE: The 'via' keyword controls the AX.25 digipeater path (WIDEn-N).
#       It is set here in aprx.conf, NOT in the exec script output.
#       {'VIA path: ' + VIA_PATH if VIA_PATH else 'VIA path: (none — direct / igate-only)'}

<beacon>
    beaconmode  both
    cycle-size  10m
    srccall     {CALLSIGN}{SSID}
{via_line}
    timeout     10
</beacon>
""".strip())


def read_counter(path: str) -> int:
    """Read the persistent counter from disk, return 0 if missing/corrupt."""
    try:
        with open(path, "r") as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def write_counter(path: str, value: int) -> None:
    """Persist the counter to disk."""
    with open(path, "w") as f:
        f.write(str(value))


def build_aprs_position(callsign: str, ssid: str,
                         lat: str, sym_table: str,
                         lon: str, sym_code: str,
                         comment: str) -> str:
    """
    Build a minimal APRS position-without-timestamp packet body.
    APRX exec beacon prepends the source path itself; we only emit the
    information field (everything after the ':').
    Format: !DDMM.mmN/DDDMM.mmW>comment
    """
    info = f"!{lat}{sym_table}{lon}{sym_code}{comment}"
    return info


def main() -> None:
    now_utc = datetime.now(timezone.utc)

    # -- Counter --
    count = read_counter(COUNTER_FILE) + 1
    write_counter(COUNTER_FILE, count)

    # -- Days until Hamvention --
    # Hamvention is a 3-day event (day 0, 1, 2 relative to opening day).
    delta = (HAMVENTION_DATE.date() - now_utc.date()).days
    if delta > 0:
        countdown_str = f"{delta}d to Hamvention"
    elif 0 <= -delta <= 2:
        countdown_str = "Hamvention TODAY!"
    else:
        countdown_str = f"Hamvention was {abs(delta) - 2}d ago"

    # -- Date/time strings --
    date_str = now_utc.strftime("%Y-%m-%d")       # e.g. 2026-04-11
    time_str = now_utc.strftime("%H:%Mz")         # e.g. 14:32z  (compact APRS style)

    # -- Comment embedded in beacon --
    comment = f"{COMMENT_PREFIX}: {countdown_str} | #{count:06d} | {date_str} {time_str}"

    aprs_info = build_aprs_position(
        callsign=CALLSIGN,
        ssid=SSID,
        lat=LAT,
        sym_table=SYMBOL_TABLE,
        lon=LON,
        sym_code=SYMBOL_CODE,
        comment=comment,
    )

    # APRX exec beacon: print exactly one line to stdout, then exit 0
    print(aprs_info)
    sys.exit(0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--show-config":
        show_config()
        sys.exit(0)
    main()

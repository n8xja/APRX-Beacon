# APRX-Beacon

An APRS beacon exec script for the [APRX](https://github.com/PhirePhly/aprx) iGate/Digipeater daemon, designed to run on a Raspberry Pi under Python 3.11. Each time APRX fires the beacon, the script emits a standards-compliant APRS position packet containing a persistent transmission counter, the current UTC date/time, and a live countdown to [Hamvention](https://hamvention.org/).

---

## Features

- **APRX `beacon exec` compatible** — outputs exactly one APRS info-field line to stdout and exits 0
- **Persistent counter** — increments on every transmission and survives reboots
- **Hamvention countdown** — counts down days to the event, shows `Hamvention TODAY!` across all 3 days, then counts days elapsed afterward
- **Configurable WIDEn-N path** — `VIA_PATH` is stored in the script config; leave it empty to omit digipeating entirely
- **`--show-config` helper** — generates the correct `aprx.conf` `<beacon>` block from your current settings
- **No external dependencies** — stdlib only, works out of the box on Raspberry Pi OS

---

## Requirements

- Raspberry Pi (any model) running Raspberry Pi OS or similar Debian-based Linux
- Python 3.11 or later
- [APRX](https://github.com/PhirePhly/aprx) installed and configured (`apt install aprx`)
- A licensed amateur radio callsign

---

## Installation

```bash
# 1. Copy the script to a system location
sudo cp aprx_beacon.py /usr/local/bin/aprx_beacon.py

# 2. Make it executable
sudo chmod +x /usr/local/bin/aprx_beacon.py

# 3. Confirm it runs correctly (counter will increment each call)
python3 /usr/local/bin/aprx_beacon.py
```

Example output:
```
!3821.90N#08145.30W#Countdown to Hamvention: 35d to Hamvention | #000001 | 2026-04-11 14:32z
```

---

## Configuration

All settings are in the `# --- Configuration ---` block near the top of the script. Edit them before deploying.

```python
# --- Configuration ---
COUNTER_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".beacon_counter")
CALLSIGN     = "NOCALL"           # Your amateur radio callsign
SSID         = "-10"              # Your SSID, or "" for none
SYMBOL_TABLE = "#"                # APRS symbol table: "/" primary, "#" alternate/overlay
SYMBOL_CODE  = "#"                # APRS symbol code within the chosen table
LAT          = "3821.90N"         # Latitude in APRS format: DDMM.mmN or DDMM.mmS
LON          = "08145.30W"        # Longitude in APRS format: DDDMM.mmE or DDDMM.mmW
COMMENT_PREFIX = "Countdown to Hamvention"
HAMVENTION_DATE = datetime(2026, 5, 16, tzinfo=timezone.utc)  # Opening day of Hamvention

# VIA path — controls AX.25 digipeater hops (set in aprx.conf via --show-config).
# Leave empty ("") to omit the via keyword entirely (direct / igate-only).
VIA_PATH = "WIDE1-1,WIDE2-1"
# ---------------------
```

### Coordinate Format

APRS coordinates use degrees and decimal minutes, **not** decimal degrees.

| Field | Format | Example |
|-------|--------|---------|
| `LAT` | `DDMM.mmN` or `DDMM.mmS` | `3821.90N` |
| `LON` | `DDDMM.mmE` or `DDDMM.mmW` | `08145.30W` |

### APRS Symbol Table & Code

The symbol is defined by two characters: a table selector and a code.

| `SYMBOL_TABLE` | `SYMBOL_CODE` | Meaning |
|----------------|---------------|---------|
| `/` | `>` | Car (primary table) |
| `/` | `-` | House (primary table) |
| `/` | `#` | Digipeater (primary table) |
| `#` | `#` | Diamond overlay (alternate table) |

A full symbol reference is available at [aprs.org/symbols](http://www.aprs.org/symbols.html).

### VIA Path Reference

| `VIA_PATH` value | Use case |
|-----------------|----------|
| `"WIDE1-1,WIDE2-1"` | Mobile or portable — recommended default |
| `"WIDE2-1"` | Fixed home station with good RF coverage |
| `"WIDE2-2"` | Fixed station in a rural or low-coverage area |
| `""` | No digipeating — direct RF + igate only |

---

## Integrating with APRX

Per the APRX specification, the AX.25 digipeater path (`via`) is **not** part of the exec script's output. It is set as a keyword on the `beacon` line in `aprx.conf`. Use the built-in helper to generate the correct block:

```bash
python3 /usr/local/bin/aprx_beacon.py --show-config
```

Example output:
```
# --- aprx.conf <beacon> block for NOCALL-10 ---
# Place this inside your <beacon> section in /etc/aprx.conf
#
# NOTE: The 'via' keyword controls the AX.25 digipeater path (WIDEn-N).
#       It is set here in aprx.conf, NOT in the exec script output.
#       VIA path: WIDE1-1,WIDE2-1

<beacon>
    beaconmode  both
    cycle-size  10m
    srccall     NOCALL-10
    beacon via WIDE1-1,WIDE2-1 exec /usr/local/bin/aprx_beacon.py
    timeout     10
</beacon>
```

Copy this block into `/etc/aprx.conf` inside your existing `<beacon>` section (or replace an existing one), then restart APRX:

```bash
sudo systemctl restart aprx
```

If `VIA_PATH` is set to `""`, the `via` keyword is omitted entirely:
```
    beacon exec /usr/local/bin/aprx_beacon.py
```

---

## Hamvention Countdown Behavior

The beacon comment automatically changes based on the current date relative to `HAMVENTION_DATE`.

| Date | Beacon comment |
|------|---------------|
| Before the event | `Countdown to Hamvention: 35d to Hamvention` |
| Opening day (Day 1 of 3) | `Countdown to Hamvention: Hamvention TODAY!` |
| Middle day (Day 2 of 3) | `Countdown to Hamvention: Hamvention TODAY!` |
| Closing day (Day 3 of 3) | `Countdown to Hamvention: Hamvention TODAY!` |
| Day after the event | `Countdown to Hamvention: Hamvention was 1d ago` |

To reuse this script for a future Hamvention, update `HAMVENTION_DATE` in the config block.

---

## The Persistent Counter

The transmission count is stored in a hidden file (`.beacon_counter`) in the same directory as the script. It increments by 1 on every execution and appears zero-padded to 6 digits in the beacon comment (e.g., `#000042`).

The counter file is created automatically on first run. If it is missing or unreadable it resets to 1 gracefully — no crash.

To reset the counter manually:

```bash
rm /usr/local/bin/.beacon_counter
```

---

## Testing

Run the script directly to verify output before connecting it to APRX:

```bash
# Single test run
python3 /usr/local/bin/aprx_beacon.py

# Multiple runs to confirm the counter increments
for i in 1 2 3; do python3 /usr/local/bin/aprx_beacon.py; done
```

Check APRX logs after restarting the service:

```bash
sudo journalctl -u aprx -f
# or
sudo tail -f /var/log/aprx/aprx-rf.log
```

---

## File Reference

| File | Purpose |
|------|---------|
| `aprx_beacon.py` | Main script — the only file needed |
| `.beacon_counter` | Auto-created; stores the persistent transmission count |

---

## License

Released under the [MIT License](https://opensource.org/licenses/MIT). Use freely for amateur radio purposes.

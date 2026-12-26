#!/usr/bin/env python3
"""
Rotating APRS beacons for aprx.

aprx runs this script from a "beacon ... exec" line in aprx.conf.  Each run
prints one APRS information field: the next beacon in a weighted rotation read
from /etc/aprx-beacons.conf.  See README.md for the config file.

    aprx_beacon.py                 send the next beacon (this is what aprx runs)
    aprx_beacon.py --next [COUNT]  show what goes out next; changes nothing
    aprx_beacon.py --check         check the config file for mistakes
    aprx_beacon.py --on NAME       turn a beacon on
    aprx_beacon.py --off NAME      turn a beacon off
    aprx_beacon.py --inject LABEL  add a beacon for a limited time
    aprx_beacon.py --injected      list injected beacons
    aprx_beacon.py --cancel LABEL  remove an injected beacon
    aprx_beacon.py --show-config   print a <beacon> block for aprx.conf

How aprx treats an exec beacon (aprx 2.9, beacon.c), which shapes this script:
  * It passes no arguments, so a run without switches has to mean "send".
  * It discards stderr, so problems are reported through syslog.
  * It waits for a newline.  If the program ends without printing one, aprx
    sends nothing and runs it again about every 10 seconds.  An empty line
    means "nothing this time", so every run must print at least that.
  * It sends every beacon line once per cycle, and a cycle takes 80 to 100
    percent of cycle-size.
"""

import argparse
import functools
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import syslog
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

DEFAULT_CONFIG = "/etc/aprx-beacons.conf"
DEFAULT_APRX_CONF = "/etc/aprx.conf"
DEFAULT_SAVE_FILE = "/var/lib/aprx-beacon/state.json"
DEFAULT_INJECT_FOLDER = "/var/lib/aprx-beacon/injected"
OLD_COUNTER_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".beacon_counter")

DEFAULT_INTERVAL = 600
APRX_DEFAULT_CYCLE = 1200    # what aprx uses when cycle-size is left out
AVERAGE_GAP = 0.9        # aprx waits 80-100% of cycle-size, so 90% on average
ENDING_SOON_DAYS = 7
LOOK_AHEAD_DAYS = 400    # long enough to see every yearly beacon once
DEFINITION_HOURS = 8     # how often telemetry names and units are repeated
MAX_INJECT_DAYS = 366
MAX_INJECT_BYTES = 4096
MAX_TEXT = 200           # aprx discards lines longer than its 254 byte buffer

# Longest text the APRS specification allows after each type's fixed part.
TEXT_LIMITS = {"position": 43, "object": 43, "status": 62, "bulletin": 67}
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
BEACON_TYPES = (*TEXT_LIMITS, "telemetry")

SETTING_KEYS = {"interval", "lat", "lon", "symbol", "save_file", "inject_folder",
                "aprx_conf", "callsign"}
BEACON_KEYS = {"active", "type", "text", "weight", "start", "stop", "days", "hours", "event",
               "default", "name", "lat", "lon", "symbol", "values"}
INJECT_KEYS = {"type", "text", "weight", "name", "lat", "lon", "symbol"}


# --------------------------------------------------------------------------
# Readings from the Pi.  Each returns None when the Pi can't provide it.
# --------------------------------------------------------------------------

def read_line(path):
    with open(path, encoding="ascii", errors="replace") as file:
        return file.readline().strip()


def cpu_temperature():
    folder = "/sys/class/thermal"
    zones = sorted(name for name in os.listdir(folder) if name.startswith("thermal_zone"))
    zones.sort(key=lambda name: "cpu" not in read_line(f"{folder}/{name}/type"))
    return int(read_line(f"{folder}/{zones[0]}/temp")) / 1000


def cpu_load():
    """Average load over 5 minutes, as a percentage of all processors."""
    return os.getloadavg()[1] / os.cpu_count() * 100


def memory_used():
    with open("/proc/meminfo", encoding="ascii") as file:
        sizes = {line.split(":")[0]: int(line.split()[1]) for line in file}
    return (1 - sizes["MemAvailable"] / sizes["MemTotal"]) * 100


def disk_used():
    disk = os.statvfs("/")
    used = disk.f_blocks - disk.f_bfree
    return used / (used + disk.f_bavail) * 100


def uptime():
    """Days since the Pi started."""
    return float(read_line("/proc/uptime").split()[0]) / 86400


def low_power():
    """True if the supply voltage has been too low since the Pi started."""
    command = shutil.which("vcgencmd")
    if command:
        done = subprocess.run([command, "get_throttled"], capture_output=True, text=True,
                              timeout=2, check=False)
        flags = re.search(r"throttled=(0x[0-9a-fA-F]+)", done.stdout)
        if flags:
            return bool(int(flags[1], 16) & 0x10001)
    # Readable without special rights, but only tells about this moment.
    folder = "/sys/class/hwmon"
    for name in os.listdir(folder):
        if read_line(f"{folder}/{name}/name") == "rpi_volt":
            return read_line(f"{folder}/{name}/in0_lcrit_alarm") == "1"
    return None


def format_uptime(days):
    minutes = int(days * 1440)
    if minutes >= 1440:
        return f"{minutes // 1440}d {minutes % 1440 // 60}h"
    return f"{minutes // 60}h {minutes % 60}m"


@dataclass(frozen=True)
class Reading:
    read: object        # function that returns the value
    show: object        # function that formats it for a beacon's text
    label: str          # at most 4 characters, which fits every telemetry channel
    unit: str           # the same
    scale: float = 1    # value = number sent * scale + offset
    offset: int = 0


READINGS = {
    "cpu_temp": Reading(cpu_temperature, "{:.0f}C".format, "Temp", "C", 0.5, -40),
    "cpu_load": Reading(cpu_load, "{:.0f}%".format, "CPU", "%"),
    "memory": Reading(memory_used, "{:.0f}%".format, "Mem", "%"),
    "disk": Reading(disk_used, "{:.0f}%".format, "Disk", "%"),
    "uptime": Reading(uptime, format_uptime, "Up", "days"),
}
PLACEHOLDERS = ("countdown", "count", "utc", *READINGS)


@functools.lru_cache(maxsize=None)      # one run uses the same numbers throughout
def take_reading(function):
    try:
        return function()
    except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError, TypeError,
            subprocess.SubprocessError):
        return None


def telemetry_number(name):
    """The 000-999 number to send for a reading, or None."""
    reading = READINGS[name]
    value = take_reading(reading.read)
    if value is None:
        return None
    number = (value - reading.offset) / reading.scale
    number = int(number) if name == "uptime" else round(number)
    return number if 0 <= number <= 999 else None


# --------------------------------------------------------------------------
# Config file
# --------------------------------------------------------------------------

class ConfigError(Exception):
    """A mistake in the config file, worded for the person editing it."""


@dataclass
class Beacon:
    name: str
    line: int
    active: bool = True
    type: str = "position"
    text: str = ""
    weight: int = 1
    start: object = None      # see parse_moment
    stop: object = None
    days: tuple = ()          # weekday numbers, Monday is 0
    hours: tuple = ()         # (from, to), each (hour, minute)
    event: tuple = None       # (first day, last day), each like start and stop
    default: bool = False
    label: str = ""           # object name or bulletin address
    lat: str = ""
    lon: str = ""
    symbol: str = ""
    values: tuple = ()        # names of the readings in telemetry
    # Only for injected beacons:
    id: str = ""              # changes when the content does
    created: float = 0
    until: float = 0
    owner: str = ""

    @property
    def key(self):
        """Name in the saved rotation; an injected label may match a config name."""
        return f"injected:{self.name}" if self.id else self.name.lower()

    @property
    def title(self):
        return f"{self.name} (injected)" if self.id else self.name


@dataclass
class AprxConf:
    """What aprx.conf says; empty when it can't be found."""
    interval: int = None        # seconds between runs of this script
    callsign: str = ""          # the one these beacons are sent from
    lat: str = ""               # from myloc
    lon: str = ""
    via: str = ""
    own_telemetry: bool = False     # aprx sends its own under the same callsign
    problem: str = ""


@dataclass
class Config:
    interval: int = DEFAULT_INTERVAL
    interval_source: str = "the built-in default"
    callsign: str = ""
    callsign_source: str = ""
    position_source: str = ""
    aprx: AprxConf = field(default_factory=AprxConf)
    aprx_path: str = DEFAULT_APRX_CONF
    save_file: str = DEFAULT_SAVE_FILE
    inject_folder: str = DEFAULT_INJECT_FOLDER
    settings: dict = field(default_factory=dict)
    beacons: list = field(default_factory=list)
    injected: list = field(default_factory=list)  # in the order they arrived
    errors: list = field(default_factory=list)    # (line number, message)
    skipped: list = field(default_factory=list)   # names of beacons with errors


def parse_yes_no(value):
    if value.lower() in ("yes", "on", "true", "1"):
        return True
    if value.lower() in ("no", "off", "false", "0"):
        return False
    raise ConfigError(f"should be yes or no, not '{value}'")


def parse_interval(value):
    """Read a time the way aprx reads cycle-size: 90s, 10m, 1h30m, or seconds."""
    if not re.fullmatch(r"(\d+[dhms]\s*)*(\d+)?", value.lower()) or not value:
        raise ConfigError(f"should look like 10m or 1h30m, not '{value}'")
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1, "": 1}
    seconds = sum(int(number) * units[unit]
                  for number, unit in re.findall(r"(\d+)([dhms]?)", value.lower()))
    if seconds < 1:
        raise ConfigError("must be more than zero")
    return seconds


def parse_day(value):
    """Return a date for YYYY-MM-DD, or (month, day) for a yearly MM-DD."""
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", value):
            return date(*map(int, value.split("-")))
        if re.fullmatch(r"\d{1,2}-\d{1,2}", value):
            month, day = map(int, value.split("-"))
            date(2000, month, day)      # a leap year, so 02-29 is accepted
            return (month, day)
    except ValueError:
        raise ConfigError(f"'{value}' is not a real date") from None
    raise ConfigError(f"should look like 2027-05-21, or 05-21 for every year, not '{value}'")


def parse_clock(value):
    match = re.fullmatch(r"(\d{1,2}):(\d\d)", value)
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ConfigError(f"should be a 24 hour time such as 17:30, not '{value}'")
    return int(match[1]), int(match[2])


def parse_moment(value):
    """A day as in parse_day, with an optional time.

    Returns a date, a datetime, (month, day) or (month, day, hour, minute).
    """
    day, *clock = re.split(r"[ T]+", value, maxsplit=1)
    day = parse_day(day)
    if not clock:
        return day
    hour, minute = parse_clock(clock[0])
    if isinstance(day, tuple):
        return (*day, hour, minute)
    return datetime(day.year, day.month, day.day, hour, minute)


def parse_hours(value):
    parts = re.split(r"\s*-\s*", value)
    if len(parts) != 2:
        raise ConfigError(f"should look like 17:00-20:00, not '{value}'")
    first = parse_clock(parts[0])
    last = (0, 0) if parts[1] == "24:00" else parse_clock(parts[1])
    if first == last != (0, 0):
        raise ConfigError("needs two different times")
    return first, last


def parse_values(value):
    names = tuple(re.split(r"[,\s]+", value.lower().strip(", ")))
    unknown = [name for name in names if name not in READINGS]
    if unknown:
        raise ConfigError(f"'{unknown[0]}' is not a reading; use {', '.join(READINGS)}")
    if len(names) > 5 or len(set(names)) < len(names):
        raise ConfigError("can have at most five readings, each once")
    return names


def parse_callsign(value):
    if not re.fullmatch(r"[A-Z0-9]{3,6}(-[A-Z0-9]{1,2})?", value.upper()):
        raise ConfigError(f"should look like N0CALL-10, not '{value}'")
    return value.upper()


def parse_event(value):
    first, *rest = (parse_day(part) for part in re.split(r"\s+to\s+", value.strip()))
    if len(rest) > 1:
        raise ConfigError("should be one date, or two dates with 'to' between them")
    last = rest[0] if rest else first
    if isinstance(first, date) != isinstance(last, date):
        raise ConfigError("both dates need a year, or neither")
    if isinstance(first, date) and last < first:
        raise ConfigError("the last day is before the first day")
    return first, last


def parse_weekdays(value):
    days = set()
    for word in re.split(r"[,\s]+", value.strip(", ")):
        short = word.lower()[:3]
        full = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        if short not in WEEKDAYS or not full[WEEKDAYS.index(short)].startswith(word.lower()):
            raise ConfigError(f"'{word}' is not a day; use Mon, Tue, Wed, Thu, Fri, Sat or Sun")
        days.add(WEEKDAYS.index(short))
    return tuple(sorted(days))


def parse_weight(value):
    if not value.isdigit() or not 1 <= int(value) <= 100:
        raise ConfigError(f"should be a whole number from 1 to 100, not '{value}'")
    return int(value)


def parse_coordinate(value, degree_digits, letters):
    example = "3821.90N" if degree_digits == 2 else "08145.30W"
    value = value.upper()
    if not re.fullmatch(rf"\d{{{degree_digits + 2}}}\.\d\d[{letters}]", value):
        raise ConfigError(f"should look like {example} (degrees, then minutes), not '{value}'")
    degrees, minutes = int(value[:degree_digits]), float(value[degree_digits:-1])
    if minutes >= 60 or degrees + minutes / 60 > (90 if degree_digits == 2 else 180):
        raise ConfigError(f"'{value}' is out of range")
    return value


def parse_lat(value):
    return parse_coordinate(value, 2, "NS")


def parse_lon(value):
    return parse_coordinate(value, 3, "EW")


def parse_symbol(value):
    if not re.fullmatch(r"[/\\0-9A-Z][!-~]", value):
        raise ConfigError(f"should be two characters: / or \\ or an overlay (0-9, A-Z), "
                          f"then the symbol, such as I#. This is '{value}'")
    return value


def parse_text(value):
    if len(value) > 1 and value[0] == value[-1] == '"':     # as written in aprx.conf
        value = value[1:-1]
    if len(value.encode("utf-8")) > MAX_TEXT:
        raise ConfigError(f"is longer than {MAX_TEXT} characters, so aprx might not send it")
    if any(ord(char) < 32 for char in value):
        raise ConfigError("contains a tab or another control character")
    rest = re.sub(r"\{(%s)\}" % "|".join(PLACEHOLDERS), "", value)
    if "{" in rest or "}" in rest:
        raise ConfigError("can only use braces for "
                          + ", ".join(f"{{{name}}}" for name in PLACEHOLDERS))
    return value


def parse_path(value):
    if not value.startswith("/"):
        raise ConfigError(f"should be a full path that starts with /, not '{value}'")
    return value


def parse_save_file(value):
    parse_path(value)
    if value.endswith("/") or os.path.isdir(value):
        return os.path.join(value, os.path.basename(DEFAULT_SAVE_FILE))
    return value


PARSERS = {
    "active": parse_yes_no, "default": parse_yes_no, "text": parse_text,
    "weight": parse_weight, "start": parse_moment, "stop": parse_moment,
    "days": parse_weekdays, "event": parse_event, "interval": parse_interval,
    "lat": parse_lat, "lon": parse_lon, "symbol": parse_symbol,
    "save_file": parse_save_file, "type": str.lower, "name": str, "hours": parse_hours,
    "values": parse_values, "inject_folder": parse_path, "aprx_conf": parse_path,
    "callsign": parse_callsign,
}


def read_sections(lines, errors):
    """Split the file into (name, line number, {key: (value, line number)}, ok)."""
    sections = []
    seen = set()
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        header = re.fullmatch(r"\[([^\]]*)\]\s*(#.*)?", line)
        if header:
            name = header[1].strip()
            section = [name, number, {}, True]
            if not name or name.lower() in seen:
                errors.append((number, f"[{name}] is used twice; every section needs its own name"
                               if name else "this section has no name"))
                section[3] = False
            seen.add(name.lower())
            sections.append(section)
            continue
        key, equals, value = line.partition("=")
        key, value = key.strip().lower(), value.strip()
        if not sections:
            errors.append((number, "this line comes before the first [section]"))
            continue
        if not equals:
            errors.append((number, f"expected 'setting = value' but found '{line}'"))
            sections[-1][3] = False
            continue
        if key != "text":       # a beacon's text may contain " #"
            value = re.split(r"\s#", value)[0].strip()
        if key in sections[-1][2]:
            errors.append((number, f"[{sections[-1][0]}] has two '{key}' lines"))
            sections[-1][3] = False
        sections[-1][2][key] = (value, number)
    return sections


def parse_section(name, values, allowed, errors):
    """Parse each value; return ({key: parsed}, True if there were no mistakes)."""
    parsed, ok = {}, True
    for key, (value, number) in values.items():
        try:
            if key not in allowed:
                raise ConfigError("is not a setting I know here")
            if value:           # "start =" with nothing after it means not set
                parsed[key] = PARSERS[key](value)
        except ConfigError as error:
            errors.append((number, f"[{name}] {key}: {error}"))
            ok = False
    return parsed, ok


def build_beacon(name, line, values, settings):
    label = values.pop("name", "")
    beacon = Beacon(name=name, line=line, label=label, **values)
    if beacon.type not in BEACON_TYPES:
        raise ConfigError(f"type should be position, status, bulletin, object or telemetry, "
                          f"not '{beacon.type}'")
    if beacon.type == "telemetry":
        if beacon.text or beacon.default:
            raise ConfigError("telemetry can't have a text line or be the default")
        if beacon.active and not settings.get("callsign"):
            raise ConfigError("telemetry needs your callsign, which was not found in aprx.conf; "
                              "put callsign = N0CALL-10 in [settings]")
        beacon.values = beacon.values or tuple(READINGS)
    elif beacon.values:
        raise ConfigError("only telemetry can have a values line")
    if not beacon.text and beacon.type in ("status", "bulletin"):
        raise ConfigError("needs a text line")
    if "{countdown}" in beacon.text and not beacon.event:
        raise ConfigError("uses {countdown}, so it needs an event date")

    start, stop = beacon.start, beacon.stop
    if (start and stop and isinstance(start, date) != isinstance(stop, date)):
        raise ConfigError("start and stop both need a year, or neither")
    if (isinstance(start, tuple) or isinstance(stop, tuple)) and not (start and stop):
        raise ConfigError("a yearly date needs both start and stop; for one day, use it for both")
    if isinstance(start, date) and stop and ends_at(stop) <= starts_at(start):
        raise ConfigError("stops before it starts")
    # Without a stop date, a beacon for a one-time event ends with the event.
    if not stop and beacon.event and isinstance(beacon.event[1], date):
        beacon.stop = beacon.event[1]
        if start and ends_at(beacon.stop) <= starts_at(start):
            raise ConfigError("starts after its event is over")

    if beacon.type in ("position", "object"):
        for key in ("lat", "lon", "symbol"):
            if not getattr(beacon, key):
                setattr(beacon, key, settings.get(key, ""))
            if not getattr(beacon, key):
                raise ConfigError(f"needs {key}, here or in [settings]"
                                  + ("" if key == "symbol" else ", or myloc in aprx.conf"))
    if beacon.type == "object" and not re.fullmatch(r"[!-~]([ -~]{0,7}[!-~])?", label):
        raise ConfigError("an object needs a name line of 1 to 9 plain characters")
    if beacon.type == "bulletin":
        beacon.label = (label or "BLN1").upper()
        if not re.fullmatch(r"BLN[0-9A-Z][0-9A-Z]{0,5}", beacon.label):
            raise ConfigError(f"a bulletin's name should be BLN and a digit or letter, "
                              f"such as BLN1, not '{label}'")
    return beacon


def load_config(path):
    """Read the config.  A mistake only takes out the beacon it is in."""
    with open(path, encoding="utf-8-sig", errors="replace") as file:
        lines = file.read().splitlines()
    config = Config()
    sections = read_sections(lines, config.errors)

    settings = {}
    for name, _, values, _ in sections:
        if name.lower() == "settings":
            settings, _ = parse_section(name, values, SETTING_KEYS, config.errors)
            break
    config.settings = settings
    config.save_file = settings.get("save_file", config.save_file)
    config.inject_folder = settings.get("inject_folder", config.inject_folder)
    aprx_conf = settings.get("aprx_conf", DEFAULT_APRX_CONF)
    aprx = config.aprx = read_aprx_conf(aprx_conf)
    config.aprx_path = aprx_conf
    if aprx.interval:
        config.interval, config.interval_source = aprx.interval, f"cycle-size in {aprx_conf}"
    elif "interval" in settings:
        config.interval, config.interval_source = settings["interval"], f"interval in {path}"

    # For these, a value in [settings] wins, so nothing about a station changes
    # on the air unless its owner removes that line.
    config.callsign_source = f"callsign in {path}"
    if "callsign" not in settings:
        settings["callsign"] = aprx.callsign
        config.callsign_source = aprx_conf
    config.callsign = settings["callsign"]
    config.position_source = f"lat and lon in {path}"
    if "lat" not in settings and "lon" not in settings and aprx.lat:
        settings.update(lat=aprx.lat, lon=aprx.lon)
        config.position_source = f"myloc in {aprx_conf}"

    for name, line, values, ok in sections:
        if name.lower() == "settings":
            continue
        parsed, values_ok = parse_section(name, values, BEACON_KEYS, config.errors)
        if ok and values_ok:
            try:
                beacon = build_beacon(name, line, parsed, settings)
                if beacon.default and any(other.default for other in config.beacons):
                    raise ConfigError("only one beacon can be the default")
                if beacon.type == "telemetry" and any(other.type == "telemetry"
                                                      for other in config.beacons):
                    raise ConfigError("only one beacon can be telemetry")
                config.beacons.append(beacon)
                continue
            except ConfigError as error:
                config.errors.append((line, f"[{name}] {error}"))
        config.skipped.append(name)
    config.errors.sort()
    config.injected, problems = load_injected(config)
    config.errors += [(0, problem) for problem in problems]
    return config


def read_aprx_conf(path):
    """Collect what this script can use from aprx.conf.  This only reads the file."""
    found = AprxConf()
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            lines = re.sub(r"\\\n", "", file.read()).splitlines()
    except OSError as error:
        found.problem = f"can't read {path}: {error.strerror}"
        return found

    mycall, source = "", ""
    interfaces = []         # [callsign, sends its own telemetry, has kiss-subifs]
    cycle, runs = APRX_DEFAULT_CYCLE, 0
    section = ""
    for line in lines:
        # Quotes hold together words such as comment "a b"; \ is not special here.
        words = [word.strip('"') for word in re.findall(r'"[^"]*"|\S+', line)]
        if not words or words[0].startswith("#"):
            continue
        keyword = words[0].lower()
        value = words[1] if len(words) > 1 else ""
        if keyword == "<beacon>":
            section, cycle, runs = keyword, APRX_DEFAULT_CYCLE, 0
        elif keyword == "</beacon>":
            if runs and found.interval is None:
                found.interval = max(1, cycle // runs)
            section = ""
        elif keyword == "<interface>":
            section = keyword
            interfaces.append(["$mycall", True, False])
        elif keyword == "<kiss-subif" and section == "<interface>":
            interfaces[-1][2] = True
            interfaces.append(["$mycall", True, False])
        elif keyword == "</interface>":
            section = ""
        elif keyword == "mycall":
            mycall = value
        elif keyword == "myloc" and [w.lower() for w in words[1:5:2]] == ["lat", "lon"]:
            try:
                found.lat, found.lon = parse_lat(words[2]), parse_lon(words[4])
            except (ConfigError, IndexError):
                pass
        elif section == "<interface>" and keyword in ("callsign", "ax25-device"):
            interfaces[-1][0] = value
        elif section == "<interface>" and keyword == "telem-to-is":
            interfaces[-1][1] = value.lower() not in ("false", "0", "no", "off", "n")
        elif section == "<beacon>" and keyword == "cycle-size":
            try:
                cycle = parse_interval(value)
            except ConfigError:
                pass
        elif section == "<beacon>" and keyword == "beacon" and "exec" in words[:-1]:
            program = words[words.index("exec") + 1]
            if os.path.basename(program) == os.path.basename(__file__):
                runs += 1
                options = {name: words[words.index(name) + 1]
                           for name in ("interface", "srccall", "via") if name in words[:-1]}
                found.via = options.get("via", "")
                source = options.get("srccall") or options.get("interface", "")

    def callsign(name):
        return (mycall if name.lower() == "$mycall" else name).upper()

    # aprx sends from srccall, or else from the callsign of the interface.
    senders = {callsign(name): telemetry
               for name, telemetry, has_subifs in interfaces if not has_subifs}
    if not source:
        source = next(iter(senders)) if len(senders) == 1 else mycall
    try:
        found.callsign = parse_callsign(callsign(source))
    except ConfigError:
        pass
    found.own_telemetry = senders.get(found.callsign, False)
    return found


# --------------------------------------------------------------------------
# Dates.  A "day" is always a date in the Pi's own time zone.
# --------------------------------------------------------------------------

def yearly_date(year, month_day):
    month, day = month_day
    if (month, day) == (2, 29) and not (year % 4 == 0 and (year % 100 or year % 400 == 0)):
        day = 28
    return date(year, month, day)


def occurrences(first, last, day):
    """Date ranges for first..last near this day: one, or last/this/next year's."""
    if isinstance(first, date):
        return [(first, last)]
    ranges = []
    for year in range(day.year - 1, day.year + 2):
        begin, end = yearly_date(year, first), yearly_date(year, last)
        if end < begin:         # crosses New Year
            end = yearly_date(year + 1, last)
        ranges.append((begin, end))
    return ranges


def starts_at(moment):
    """The first instant of a date, or the datetime itself."""
    if isinstance(moment, datetime):
        return moment
    return datetime(moment.year, moment.month, moment.day)


def ends_at(moment):
    """When a stop is over: at its time, or at the end of its day."""
    if isinstance(moment, datetime):
        return moment
    return starts_at(moment) + timedelta(1)


def yearly_moment(year, value):
    day = yearly_date(year, value[:2])
    return datetime(day.year, day.month, day.day, *value[2:]) if len(value) > 2 else day


def window(beacon, now):
    """The start/stop range that contains this local time, or None.

    The end is the first instant after the range.
    """
    if isinstance(beacon.start, tuple):
        for year in (now.year - 1, now.year):
            begin = starts_at(yearly_moment(year, beacon.start))
            end = ends_at(yearly_moment(year, beacon.stop))
            if end <= begin:        # crosses New Year
                end = ends_at(yearly_moment(year + 1, beacon.stop))
            if begin <= now < end:
                return begin, end
        return None
    begin = starts_at(beacon.start) if beacon.start else datetime.min
    end = ends_at(beacon.stop) if beacon.stop else datetime.max
    return (begin, end) if begin <= now < end else None


def is_scheduled(beacon, now):
    """True if the beacon's dates, days and hours include this local time."""
    if beacon.default or window(beacon, now) is None:
        return False
    day = now
    if beacon.hours:
        first, last = beacon.hours
        clock = (now.hour, now.minute)
        if first < last:
            if not first <= clock < last:
                return False
        elif clock < last:          # after midnight, so it began yesterday
            day = now - timedelta(1)
        elif clock < first:
            return False
    return not beacon.days or day.weekday() in beacon.days


def change_times(beacons):
    """Times of day, as (hour, minute), when any of these beacons may start or stop."""
    times = {(0, 0)}
    for beacon in beacons:
        times.update(beacon.hours)
        for moment in (beacon.start, beacon.stop):
            if isinstance(moment, datetime):
                times.add((moment.hour, moment.minute))
            elif isinstance(moment, tuple):
                times.add((*moment[2:], 0, 0)[:2])
    return sorted(times)


def moments_ahead(beacons, now):
    """Now, then every later time when any of these beacons may start or stop."""
    times = change_times(beacons)
    yield now
    for offset in range(LOOK_AHEAD_DAYS):
        day = starts_at(now.date() + timedelta(offset))
        for hour, minute in times:
            moment = day.replace(hour=hour, minute=minute)
            if moment > now:
                yield moment


def next_scheduled(beacon, now):
    if isinstance(beacon.start, date):
        now = max(now, starts_at(beacon.start))
    return next((when for when in moments_ahead([beacon], now) if is_scheduled(beacon, when)),
                None)


def days_away(count):
    return {0: "today", 1: "tomorrow", -1: "yesterday"}.get(
        count, f"in {count} days" if count > 0 else f"{-count} days ago")


def countdown(beacon, now):
    day = now.date()
    ranges = occurrences(*beacon.event, day)
    if any(first <= day <= last for first, last in ranges):
        return "today"
    past = [last for _, last in ranges if last < day]
    coming = [first for first, _ in ranges if first > day]
    if past and coming:
        # A yearly event that is just over: say "2 days ago" while this year's
        # run of the beacon lasts, not "in 363 days".
        begin, end = window(beacon, now) or (datetime.max, datetime.max)
        if beacon.start and starts_at(past[-1]) >= starts_at(begin.date()) \
                and starts_at(coming[0]) >= end:
            coming = []
    return days_away((coming[0] - day).days if coming else (past[-1] - day).days)


# --------------------------------------------------------------------------
# Rotation
# --------------------------------------------------------------------------

@dataclass
class State:
    """What is remembered between runs."""
    count: int = 0            # beacons sent so far
    last: str = ""            # name of the last beacon sent
    last_time: float = 0
    weights: dict = field(default_factory=dict)
    credits: dict = field(default_factory=dict)
    aired: list = field(default_factory=list)       # ids of injected beacons sent so far
    telemetry: dict = field(default_factory=dict)   # see next_telemetry


def beacons_on_air(config, when):
    now = datetime.fromtimestamp(when)
    scheduled = [b for b in config.beacons if b.active and is_scheduled(b, now)]
    # Telemetry and injected beacons don't take the place of the default, or
    # the station's position could disappear while they are on the air.
    if all(b.type == "telemetry" for b in scheduled):
        scheduled = [b for b in config.beacons if b.active and b.default] + scheduled
    on_air = [b for b in scheduled if b.type != "telemetry" or telemetry_channels(b)]
    return on_air + [b for b in config.injected if when < b.until]


def carry_credits(state, weights):
    """The credits to continue with; adjusted when beacons came, went or changed.

    Starting from zero each time would favor heavy beacons, and light ones
    might never air if something is injected often.  Everyone still on the air
    keeps their credit, centered so that new beacons, at zero, fit in.
    """
    if state.weights == weights:
        return state.credits
    total = sum(weights.values())
    kept = {name: state.credits[name] for name in weights if name in state.credits}
    middle = sum(kept.values()) // len(kept) if kept else 0
    return {name: max(-total, min(total, credit - middle)) for name, credit in kept.items()}


def advance(config, state, when):
    """Pick the beacon for this time; return (beacon or None, state after it).

    Smooth weighted round robin: each beacon earns its weight as credit every
    turn, the one with the most credit goes out, and it pays back the total.
    A weight of 2 airs twice as often, spread out instead of back to back.
    An injected beacon that has not aired yet goes first, oldest first.
    Sending and --next both use this, which is why the preview is exact.
    """
    on_air = beacons_on_air(config, when)
    if not on_air:
        return None, state
    weights = {b.key: b.weight for b in on_air}
    old = carry_credits(state, weights)
    credits = {key: old.get(key, 0) + weight for key, weight in weights.items()}
    aired = [b.id for b in on_air if b.id in state.aired]
    waiting = [b for b in on_air if b.id and b.id not in aired]
    if waiting:
        chosen = waiting[0]
        aired.append(chosen.id)
    else:
        chosen = max(on_air, key=lambda b: (credits[b.key], b.key != state.last))
    credits[chosen.key] -= sum(weights.values())
    telemetry = state.telemetry
    if chosen.type == "telemetry":
        telemetry = next_telemetry(config, chosen, telemetry, when)
    return chosen, State(state.count + 1, chosen.key, when, weights, credits, aired, telemetry)


def advance_by_clock(config, state, when):
    """Pick by the time of day, for when the place in the rotation can't be saved."""
    on_air = beacons_on_air(config, when)
    turn = int(when / (config.interval * AVERAGE_GAP))
    total = sum(b.weight for b in on_air)
    if not total:
        return None, state
    chosen, step = None, State(aired=[b.id for b in on_air if b.id])
    for _ in range(turn % total + 1):
        chosen, step = advance(config, step, when)
    if chosen.type == "telemetry":      # names now and then, otherwise numbers
        cycle = turn // total
        step.telemetry = {**step.telemetry, "step": min(cycle % 20, len(DEFINITIONS)),
                          "number": cycle % 1000}
    step.count = state.count + 1
    return chosen, step


# --------------------------------------------------------------------------
# Packets
# --------------------------------------------------------------------------

DEFINITIONS = ("PARM", "UNIT", "EQNS", "BITS")


def telemetry_channels(beacon):
    """The readings that can be sent now.  "low_power" is the on/off flag.

    Receivers show a blank number as zero, so a reading the Pi can't provide
    must not have a channel at all.
    """
    names = [name for name in beacon.values if telemetry_number(name) is not None]
    if take_reading(low_power) is not None:
        names.append("low_power")
    return names


def next_telemetry(config, beacon, last, when):
    """What the telemetry beacon sends this time.

    step 0-3 is one of DEFINITIONS and step 4 is the numbers.  Definitions go
    out first, again every DEFINITION_HOURS, and when the channels change.
    """
    channels = telemetry_channels(beacon)
    about = [config.callsign, *channels]
    step, since, number = last.get("step", 0), last.get("since", 0), last.get("number", -1)
    if last.get("about") != about:
        step = 0
    elif step < len(DEFINITIONS):
        step += 1
    elif not 0 <= when - since < DEFINITION_HOURS * 3600:
        step = 0
    if step == 0:
        since = when
    if step == len(DEFINITIONS):
        number = (number + 1) % 1000
    return {"about": about, "step": step, "since": since, "number": number}


def telemetry_packet(turn):
    callsign, *channels = turn["about"]
    flag = "low_power" in channels
    names = [name for name in channels if name != "low_power"]
    if turn["step"] == len(DEFINITIONS):
        numbers = [telemetry_number(name) or 0 for name in names] + [0] * (5 - len(names))
        bits = f"{int(bool(take_reading(low_power)))}0000000" if flag else "00000000"
        return f"T#{turn['number']:03d},{','.join(f'{n:03d}' for n in numbers)},{bits}"

    kind = DEFINITIONS[turn["step"]]
    readings = [READINGS[name] for name in names]
    if kind == "EQNS":
        fields = [f"0,{r.scale:g},{r.offset}" for r in readings]
    elif kind == "BITS":
        fields = ["11111111", "Raspberry Pi health"]
    else:
        fields = [r.label if kind == "PARM" else r.unit for r in readings]
        if flag:
            fields += [""] * (5 - len(fields)) + ["LoPwr" if kind == "PARM" else "yes"]
    return f":{callsign:<9}:{kind}.{','.join(fields)}"


def fill_text(beacon, count, when):
    text = beacon.text
    if beacon.event:
        text = text.replace("{countdown}", countdown(beacon, datetime.fromtimestamp(when)))
    for name, reading in READINGS.items():
        if f"{{{name}}}" in text:
            value = take_reading(reading.read)
            text = text.replace(f"{{{name}}}", "n/a" if value is None else reading.show(value))
    utc = datetime.fromtimestamp(when, timezone.utc)
    return text.replace("{count}", f"{count:06d}").replace("{utc}", f"{utc:%Y-%m-%d %H:%Mz}")


def packet(beacon, state, when):
    """The APRS information field for this beacon, given the state after advance()."""
    if beacon.type == "telemetry":
        return telemetry_packet(state.telemetry)
    text = fill_text(beacon, state.count, when)
    if beacon.type == "status":
        return f">{text}"
    if beacon.type == "bulletin":
        return f":{beacon.label:<9}:{text}"
    place = f"{beacon.lat}{beacon.symbol[0]}{beacon.lon}{beacon.symbol[1]}"
    if beacon.type == "object":
        stamp = datetime.fromtimestamp(when, timezone.utc).strftime("%d%H%Mz")
        return f";{beacon.label:<9}*{stamp}{place}{text}"
    return f"!{place}{text}"


# --------------------------------------------------------------------------
# Saved state
# --------------------------------------------------------------------------

def check_telemetry(data):
    if not data:
        return {}
    return {"about": [str(name) for name in data["about"]], "since": float(data["since"]),
            "step": min(max(int(data["step"]), 0), len(DEFINITIONS)),
            "number": int(data["number"])}


def load_state(path):
    """Return (state, problem or None).  A missing file is a normal first run."""
    problem = None
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        return State(count=int(data["count"]), last=str(data["last"]),
                     last_time=float(data["last_time"]),
                     weights={str(k): int(v) for k, v in data["weights"].items()},
                     credits={str(k): int(v) for k, v in data["credits"].items()},
                     aired=[str(name) for name in data.get("aired", [])],
                     telemetry=check_telemetry(data.get("telemetry", {}))), None
    except FileNotFoundError:
        pass
    except OSError as error:
        problem = f"can't read {path}: {error.strerror}"
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        problem = f"{path} is damaged; starting over"
    try:        # carry on from the counter of the first version of this script
        with open(OLD_COUNTER_FILE, encoding="utf-8") as file:
            return State(count=max(0, int(file.read()))), problem
    except (OSError, ValueError):
        return State(), problem


def write_file(path, text, mode=0o644, owner=None):
    """Replace a file in one step, so a power cut can't leave half of it."""
    handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".aprx-beacon-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", errors="surrogateescape",
                       newline="") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        if owner:
            os.chown(temporary, *owner)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def save_state(path, state):
    """Return None, or a description of why it could not be saved."""
    try:
        os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
        write_file(path, json.dumps(vars(state)) + "\n")
    except OSError as error:
        return f"can't save the counter and rotation in {path}: {error.strerror}"
    return None


def can_save(path):
    """True if save_state should work: the closest existing folder is writable."""
    folder = os.path.dirname(path)
    while not os.path.lexists(folder):
        folder = os.path.dirname(folder)
    return os.path.isdir(folder) and os.access(folder, os.W_OK) and not os.path.isdir(path)


# --------------------------------------------------------------------------
# Injected beacons
#
# Each is a small JSON file in a folder that anyone on the Pi can add to, as in
# /tmp: people can only replace or remove their own files.  aprx may run as
# another account, so files are readable by everyone, and because anyone can
# write them, nothing in them is trusted.  To limit who can inject, give the
# folder a group and mode 3770 instead of 1777.
# --------------------------------------------------------------------------

def read_injected(path, settings):
    """Return the beacon in this file.  Raises ConfigError or OSError."""
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(handle, "rb") as file:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_INJECT_BYTES:
            raise ConfigError("is not an injected beacon")
        content = file.read(MAX_INJECT_BYTES)
    try:
        data = json.loads(content)
        created, until = float(data["created"]), float(data["until"])
        datetime.fromtimestamp(created), datetime.fromtimestamp(until)
        values = {str(key): (str(value), 0) for key, value in data["beacon"].items()}
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError,
            RecursionError):
        raise ConfigError("is damaged") from None
    label = os.path.basename(path).removesuffix(".json")
    beacon = build_injected(label, values, settings)
    beacon.created, beacon.until = created, until
    beacon.id = f"{label}@{created:.3f}"
    try:
        beacon.owner = pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        beacon.owner = str(info.st_uid)
    return beacon


def build_injected(label, values, settings):
    errors = []
    parsed, _ = parse_section(label, values, INJECT_KEYS, errors)
    if errors:
        raise ConfigError(errors[0][1])
    parsed.setdefault("type", "bulletin")
    if parsed["type"] == "telemetry":
        raise ConfigError("telemetry can't be injected")
    if not parsed.get("text"):
        raise ConfigError("needs a text")
    return build_beacon(label, 0, parsed, settings)


def load_injected(config):
    """Return (current injected beacons, oldest first; problems)."""
    beacons, problems = [], []
    try:
        names = sorted(os.listdir(config.inject_folder))
    except OSError:
        return [], []       # nothing has been injected here
    for name in names:
        if not name.endswith(".json") or name.startswith("."):
            continue
        path = os.path.join(config.inject_folder, name)
        try:
            beacon = read_injected(path, config.settings)
        except FileNotFoundError:
            continue
        except (ConfigError, OSError) as error:
            problems.append(f"injected beacon {path}: {error}")
            continue
        if beacon.until > time.time():
            beacons.append(beacon)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass        # someone else's; being expired is enough
    beacons.sort(key=lambda b: (b.created, b.name))
    return beacons, problems


def make_folder(path):
    """Create the folder for injected beacons and open it to everyone, if needed."""
    if not os.path.isdir(path):
        os.makedirs(path, mode=0o755)
        os.chmod(path, 0o1777)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def log(message):
    syslog.syslog(syslog.LOG_WARNING, message)
    print(message, file=sys.stderr)


def format_error(error):
    line, message = error
    return f"line {line}: {message}" if line else message


def next_packet(path):
    """Advance the rotation and return what to send, or "" for nothing."""
    try:
        config = load_config(path)
    except OSError as error:
        log(f"can't read {path}: {error.strerror}; nothing sent")
        return ""
    for error in config.errors:
        log(f"{path} {format_error(error)}")
    now = time.time()
    state, problem = load_state(config.save_file)
    if problem:
        log(problem)
    beacon, new_state = advance(config, state, now)
    if beacon is None:
        log("no beacon is active and there is no default; nothing sent")
        return ""
    problem = save_state(config.save_file, new_state)
    if problem:
        log(f"{problem}; choosing the beacon by the clock instead")
        beacon, new_state = advance_by_clock(config, state, now)
    return packet(beacon, new_state, now)


def command_send(path):
    syslog.openlog("aprx_beacon")
    line = ""
    try:
        line = next_packet(path)
    except Exception as error:      # aprx must get its newline whatever happens
        log(f"unexpected problem, nothing sent: {type(error).__name__}: {error}")
    sys.stdout.buffer.write(line.encode("utf-8", "replace") + b"\n")
    return 0 if line else 1


def format_time(when):
    return f"{datetime.fromtimestamp(when):%a %b %d %H:%M}"


def format_day(day, today):
    year = "" if day.year == today.year else f", {day.year}"
    return f"{day:%a %b} {day.day}{year} ({days_away((day - today).days)})"


def format_moment(moment, now):
    """A day, with the time unless it is midnight."""
    clock = "" if (moment.hour, moment.minute) == (0, 0) else f" at {moment:%H:%M}"
    return format_day(moment.date(), now.date()) + clock


def format_end(end, now):
    """The end of a window: "last day ..." after a whole day, or "until" a time."""
    if (end.hour, end.minute) == (0, 0):
        return f"last day {format_day(end.date() - timedelta(1), now.date())}"
    return f"until {format_moment(end, now)}"


def describe(beacon, now):
    """Return (heading, detail) for the beacon's place in the status lists."""
    if not beacon.active:
        return "Turned off", ""
    if beacon.default:
        return "Default", "sent only when nothing else is active"
    schedule = []
    if beacon.days:
        schedule.append("on " + ", ".join(WEEKDAYS[d].capitalize() for d in beacon.days))
    if beacon.hours:
        schedule.append("{:02d}:{:02d}-{:02d}:{:02d}".format(*beacon.hours[0], *beacon.hours[1]))
    upcoming = next_scheduled(beacon, now)
    if upcoming == now:
        notes = [f"weight {beacon.weight}", *schedule]
        end = window(beacon, now)[1]
        if end != datetime.max:
            notes.append(format_end(end, now))
            if end - now <= timedelta(ENDING_SOON_DAYS + 1):
                notes.append("ENDING SOON")
        if beacon.type == "telemetry" and not telemetry_channels(beacon):
            notes.append("NOT SENT, because no readings are available")
        return "On the air now", "; ".join(notes)
    if upcoming:
        return "Waiting", "; ".join([f"next on {format_moment(upcoming, now)}", *schedule])
    if isinstance(beacon.stop, date) and ends_at(beacon.stop) <= now:
        end = ends_at(beacon.stop)
        if isinstance(beacon.stop, datetime):
            return "Expired", f"ended {format_moment(end, now)}"
        return "Expired", f"last day was {format_day(beacon.stop, now.date())}"
    return "Waiting", "no matching day in the next year"


def describe_injected(beacon, state, when):
    until = datetime.fromtimestamp(beacon.until)
    minutes = max(1, round((beacon.until - when) / 60))
    left = f"{minutes} min" if minutes < 120 else f"{minutes // 60}h {minutes % 60}m"
    turn = "has aired" if beacon.id in state.aired else "goes first"
    return (f"{beacon.type}{' ' + beacon.label if beacon.label else ''}; weight {beacon.weight}; "
            f"until {until:%a %H:%M} ({left} left); by {beacon.owner}; {turn}")


def print_injected(config, state, now):
    width = max((len(b.name) for b in config.injected), default=0)
    for beacon in config.injected:
        print(f"  {beacon.name:<{width}}  {describe_injected(beacon, state, now)}")
        print(f"  {'':<{width}}  {fill_text(beacon, state.count + 1, now)}")


def next_turn(config, state, now):
    """Estimate when aprx runs the script next."""
    if 0 < state.last_time <= now:
        return max(now, state.last_time + config.interval * AVERAGE_GAP)
    return now


def command_next(path, count):
    config = load_config(path)
    state, problem = load_state(config.save_file)
    saved = state
    now = time.time()
    local = datetime.fromtimestamp(now)
    gap = config.interval * AVERAGE_GAP

    print(f"Now: {format_time(now)}")
    if problem:
        print(f"Note: {problem}")
    if 0 < state.last_time <= now:
        print(f"Last sent: {format_time(state.last_time)}  {state.last.removeprefix('injected:')}")
        if now - state.last_time > 2 * config.interval:
            print(f"Note: that is longer ago than expected. Is aprx running, "
                  f"and can it write {config.save_file}?")
    else:
        print("Last sent: nothing yet")
    print(f"Cycle: {format_interval(config.interval)}, from {config.interval_source}")

    print(f"\nNext {count} (the order is exact, the times are estimates):")
    when = next_turn(config, state, now)
    width = max((len(b.title) for b in config.beacons + config.injected), default=0)
    for number in range(1, count + 1):
        beacon, state = advance(config, state, when)
        if beacon is None:
            print(f"{number:4}  {format_time(when)}  (nothing is active, so nothing is sent)")
        else:
            text = (telemetry_packet(state.telemetry) if beacon.type == "telemetry"
                    else fill_text(beacon, state.count, when))
            print(f"{number:4}  {format_time(when)}  {beacon.title:<{width}}  {text}")
        when += gap

    if config.injected:
        print("\nInjected:")
        print_injected(config, saved, now)
    groups = {}
    for beacon in config.beacons:
        heading, detail = describe(beacon, local)
        groups.setdefault(heading, []).append((beacon.name, detail))
    for heading in ("On the air now", "Default", "Waiting", "Expired", "Turned off"):
        if heading in groups:
            print(f"\n{heading}:")
            for name, detail in groups[heading]:
                print(f"  {name:<{width}}  {detail}".rstrip())
    if config.errors:
        print("\nThe config file has mistakes. Run --check to see them.")
        if config.skipped:
            print(f"Skipped until fixed: {', '.join(config.skipped)}")
    return 0


def text_warnings(beacon, times):
    """Warnings about the text, which can be longer at some of these times."""
    limit = TEXT_LIMITS[beacon.type]
    longest = max((fill_text(beacon, 999999, when) for when in times), key=len)
    if len(longest) > limit:
        yield (f"text can be {len(longest)} characters; APRS allows {limit} for a "
               f"{beacon.type}, so some radios may cut it off: {longest}")
    if re.search(r"[|~]", beacon.text):
        yield "text contains | or ~, which APRS reserves for other uses"
    if not beacon.text.isascii():
        yield "text contains characters some radios can't show, such as curly quotes"
    for name, reading in READINGS.items():
        if f"{{{name}}}" in beacon.text and take_reading(reading.read) is None:
            yield f"{{{name}}} is not available on this computer, so it is sent as n/a"


def packets_to_show(config, beacon, now):
    if beacon.type != "telemetry":
        return [packet(beacon, State(count=1), now)]
    turn, packets = {}, []
    if config.callsign and telemetry_channels(beacon):
        for _ in range(len(DEFINITIONS) + 1):
            turn = next_telemetry(config, beacon, turn, now)
            packets.append(telemetry_packet(turn))
    return packets


def command_check(path):
    config = load_config(path)
    now = time.time()
    local = datetime.fromtimestamp(now)
    warnings = []

    for beacon in config.beacons:
        print(f"[{beacon.name}] {beacon.type}, {describe(beacon, local)[0].lower()}")
        for line in packets_to_show(config, beacon, now):
            print(f"    {line}")
        found = []
        if beacon.type == "telemetry":
            missing = [name for name in beacon.values if telemetry_number(name) is None]
            if missing:
                found.append(f"not available on this computer, so not sent: {', '.join(missing)}")
        else:
            times = [when.timestamp() for when in moments_ahead([beacon], local)
                     if is_scheduled(beacon, when)] or [now]
            found += text_warnings(beacon, times)
        if beacon.default and (beacon.start or beacon.stop or beacon.days or beacon.hours):
            found.append("is the default, so its dates and hours are ignored")
        warnings += [f"line {beacon.line}: [{beacon.name}] {message}" for message in found]
    if config.injected:
        print("\nInjected:")
        print_injected(config, load_state(config.save_file)[0], now)
    if not any(b.default and b.active for b in config.beacons):
        warnings.append("there is no active default beacon, so nothing is sent when "
                        "no other beacon is active")
    for when in moments_ahead(config.beacons, local):
        on_air = [b for b in beacons_on_air(config, when.timestamp()) if not b.id]
        if on_air and not any(b.type == "position" for b in on_air):
            warnings.append(f"at some times, first on {format_moment(when, local)}, your "
                            f"station's position is not sent: only "
                            f"{', '.join(b.name for b in on_air)}. Keep a position beacon "
                            f"active at all times to avoid that")
            break

    settings, aprx = config.settings, config.aprx
    position = f"{settings.get('lat', '')} {settings.get('lon', '')}".strip()
    print("\nStation:")
    for title, value, source in (
            ("Cycle", format_interval(config.interval), config.interval_source),
            ("Callsign", config.callsign, config.callsign_source),
            ("Position", position, config.position_source),
            ("Path", aprx.via, config.aprx_path)):
        print(f"  {title:<8}  " + (f"{value}, from {source}" if value else "not found"))
    if aprx.problem:
        warnings.append(aprx.problem)
    if aprx.lat and config.position_source.startswith("lat"):
        if (settings.get("lat"), settings.get("lon")) == (aprx.lat, aprx.lon):
            print(f"  You can delete lat and lon from [settings]: myloc in {config.aprx_path} "
                  f"is the same.")
        else:
            warnings.append(f"your beacons use lat and lon from [settings], but myloc in "
                            f"{config.aprx_path} is {aprx.lat} {aprx.lon}. To use that one, "
                            f"delete lat and lon from [settings]")
    if config.callsign_source.startswith("callsign") and aprx.callsign not in ("", config.callsign):
        warnings.append(f"[settings] says callsign = {config.callsign}, but {config.aprx_path} "
                        f"sends from {aprx.callsign}. Telemetry only works if they match")
    if aprx.own_telemetry and any(b.type == "telemetry" and b.active for b in config.beacons):
        warnings.append(f"aprx also sends its own telemetry, about radio traffic, as "
                        f"{aprx.callsign}, so sites such as aprs.fi would mix up the two. To "
                        f"send only the Pi's, put  telem-to-is false  in the <interface> "
                        f"section of {config.aprx_path} and restart aprx")
    print(f"Counter and rotation are saved in {config.save_file}")
    if not can_save(config.save_file):
        if os.geteuid() == 0:
            warnings.append(f"{config.save_file} can't be written; see save_file in [settings]")
        else:
            print("    You can't write there, but aprx normally runs as root. "
                  "Use sudo with --check to test that.")
    for message in warnings:
        print(f"Warning: {message}")
    for error in config.errors:
        print(f"MISTAKE: {format_error(error)}")
    if config.skipped:
        print(f"Skipped until fixed: {', '.join(config.skipped)}")
    print(f"\n{len(config.beacons)} usable beacons, {len(config.errors)} mistakes, "
          f"{len(warnings)} warnings")
    return 1 if config.errors else 0


def command_switch(path, name, on):
    path = os.path.realpath(path)
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as file:
        lines = file.read().splitlines(keepends=True)
    header, active_lines, names, inside = None, [], [], False
    for index, line in enumerate(lines):
        section = re.match(r"\s*\[([^\]]*)\]", line)
        if section:
            found = section[1].strip()
            inside = found.lower() == name.lower() and found.lower() != "settings"
            if inside:
                header, name = index, found
            if found.lower() != "settings":
                names.append(found)
        elif inside and re.match(r"\s*active\s*=", line, re.IGNORECASE):
            active_lines.append(index)
    if header is None:
        print(f"There is no beacon called '{name}'. Beacons: {', '.join(names)}", file=sys.stderr)
        return 1

    word = "yes" if on else "no"
    for index in active_lines:
        lines[index] = re.sub(r"(=[ \t]*)[^\s#]*", lambda m: m[1] + word, lines[index], count=1)
    if not active_lines:
        ending = "\r\n" if lines[header].endswith("\r\n") else "\n"
        lines[header] = lines[header].rstrip("\r\n") + ending
        lines.insert(header + 1, f"active = {word}{ending}")
    info = os.stat(path)
    write_file(path, "".join(lines), info.st_mode & 0o7777, (info.st_uid, info.st_gid))

    print(f"{name} is now {'on' if on else 'off'}.")
    config = load_config(path)
    for beacon in config.beacons:
        if on and beacon.name == name:
            heading, detail = describe(beacon, datetime.now())
            print(f"{heading}: {detail}")
    if name in config.skipped:
        print("It has a mistake in the config file, so it can't be sent. Run --check.")
    return 0


def format_interval(seconds):
    text = ""
    for unit, size in (("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            text += f"{seconds // size}{unit}"
            seconds %= size
    return text


def command_show_config(path):
    config = load_config(path)
    via = config.aprx.via or "WIDE1-1,WIDE2-1"
    print(f"""\
# For {config.aprx_path}. Set "via" to the path you want, or leave out
# "via {via}" to send without digipeating.
<beacon>
    cycle-size  {format_interval(config.interval)}
    beacon via {via} exec {os.path.abspath(__file__)}
</beacon>""")
    return 0


def inject_path(config, label):
    label = label.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", label):
        raise ConfigError("a label can have up to 31 letters, digits, - and _")
    return os.path.join(config.inject_folder, f"{label}.json")


def command_inject(path, options):
    config = load_config(path)
    now = time.time()
    try:
        file = inject_path(config, options.inject)
        label = os.path.basename(file).removesuffix(".json")
        if not options.duration:
            raise ConfigError("needs a time limit, such as --for 45m or --for 2h")
        try:
            duration = parse_interval(options.duration)
        except ConfigError as error:
            raise ConfigError(f"--for {error}") from None
        if duration > MAX_INJECT_DAYS * 86400:
            raise ConfigError(f"--for can be at most {MAX_INJECT_DAYS}d")
        values = {key: getattr(options, key) for key in sorted(INJECT_KEYS)
                  if getattr(options, key) is not None}
        beacon = build_injected(label, {k: (v, 0) for k, v in values.items()}, config.settings)
    except ConfigError as error:
        print(f"Not injected: {error}", file=sys.stderr)
        return 1

    # The same beacon again only moves its end, so that a program can keep one
    # going by repeating the command without it jumping the queue every time.
    old = next((b for b in config.injected if b.name == label), None)
    content = ("type", "text", "weight", "label", "lat", "lon", "symbol")
    same = old and all(getattr(old, key) == getattr(beacon, key) for key in content)
    data = {"created": old.created if same else now, "until": now + duration, "beacon": values}
    try:
        make_folder(config.inject_folder)
        write_file(file, json.dumps(data) + "\n")
    except PermissionError:
        if old:
            print(f"Not injected: {old.owner} already has one called {label}. "
                  f"Use another label, or sudo.", file=sys.stderr)
        else:
            print(f"Not injected: you can't write in {config.inject_folder}. Run this once: "
                  f"sudo {os.path.basename(__file__)} --setup", file=sys.stderr)
        return 1

    config = load_config(path)
    state, _ = load_state(config.save_file)
    action = "Extended" if same else "Replaced" if old else "Injected"
    print(f"{action} {label}, until {format_time(now + duration)}.")
    when = next_turn(config, state, now)
    if not same:
        ahead = [b.id for b in config.injected if b.id not in state.aired]
        place = next((n for n, name in enumerate(ahead) if name.startswith(f"{label}@")), 0)
        when += place * config.interval * AVERAGE_GAP
        print(f"It should first air at about {datetime.fromtimestamp(when):%H:%M}.")
        if when >= now + duration:
            print("Warning: that is after it ends, so it may never air. Use a longer --for.")
    for message in text_warnings(beacon, [now]):
        print(f"Warning: {message}")
    if beacon.type in ("bulletin", "object"):
        local = datetime.fromtimestamp(now)
        others = [b.title for b in config.beacons + config.injected
                  if (b.type, b.label) == (beacon.type, beacon.label) and b.name != label
                  and (b.id or b.active and is_scheduled(b, local))]
        if others:
            print(f"Warning: {', '.join(others)} also uses {beacon.label}. Radios show only "
                  f"the latest one, so give this one a different --name.")
    return 0


def command_injected(path):
    config = load_config(path)
    if config.injected:
        print_injected(config, load_state(config.save_file)[0], time.time())
    else:
        print("No injected beacons.")
    for _, message in (error for error in config.errors if not error[0]):
        print(f"Skipped: {message}")
    return 0


def command_cancel(path, label):
    config = load_config(path)
    try:
        os.unlink(inject_path(config, label))
    except (FileNotFoundError, ConfigError):
        names = ", ".join(b.name for b in config.injected) or "none"
        print(f"There is no injected beacon called '{label}'. Injected: {names}",
              file=sys.stderr)
        return 1
    except PermissionError:
        print("Someone else injected that one. Try again with sudo.", file=sys.stderr)
        return 1
    print(f"Cancelled {label.lower()}.")
    return 0


def command_setup(path):
    folder = load_config(path).inject_folder
    make_folder(folder)
    print(f"Injected beacons are kept in {folder}")
    return 0


def positive(value):
    number = int(value)
    if not 1 <= number <= 1000:
        raise ValueError
    return number


def main(arguments=None):
    parser = argparse.ArgumentParser(
        prog="aprx_beacon.py",
        description="Rotating APRS beacons for aprx. Without switches it sends the next "
                    "beacon, which moves the rotation on; that is how aprx runs it.")
    parser.add_argument("--config", metavar="FILE", default=DEFAULT_CONFIG,
                        help="config file to use (default: %(default)s)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--next", metavar="COUNT", nargs="?", type=positive, const=10,
                       help="show the next beacons (default 10) and the status of all of "
                            "them, without moving the rotation on")
    group.add_argument("--check", action="store_true", help="check the config file for mistakes")
    group.add_argument("--on", metavar="NAME", help="turn a beacon on")
    group.add_argument("--off", metavar="NAME", help="turn a beacon off")
    group.add_argument("--show-config", action="store_true",
                       help="print a <beacon> block for aprx.conf")
    group.add_argument("--inject", metavar="LABEL",
                       help="add a beacon for a limited time; needs --text and --for")
    group.add_argument("--injected", action="store_true", help="list the injected beacons")
    group.add_argument("--cancel", metavar="LABEL", help="remove an injected beacon")
    group.add_argument("--setup", action="store_true",
                       help="make the folder for injected beacons (install.sh does this)")
    extra = parser.add_argument_group("for --inject")
    extra.add_argument("--text", help="what to say")
    extra.add_argument("--for", dest="duration", metavar="TIME",
                       help="how long to keep sending it, such as 45m, 2h or 1d")
    extra.add_argument("--type", choices=sorted(TEXT_LIMITS), help="default: bulletin")
    extra.add_argument("--weight", help="share of the air time, 1 to 100 (default: 1)")
    extra.add_argument("--name", help="bulletin such as BLN2 (default: BLN1), or object name")
    extra.add_argument("--lat", help="for an object or position, such as 3821.90N")
    extra.add_argument("--lon", help="for an object or position, such as 08145.30W")
    extra.add_argument("--symbol", help="for an object or position, such as /E")
    options = parser.parse_args(arguments)
    if options.inject is None and any(getattr(options, key) is not None
                                      for key in (*INJECT_KEYS, "duration")):
        parser.error("--text, --for and the like only go with --inject")

    try:
        if options.next:
            return command_next(options.config, options.next)
        if options.check:
            return command_check(options.config)
        if options.on or options.off:
            return command_switch(options.config, options.on or options.off, bool(options.on))
        if options.inject is not None:
            return command_inject(options.config, options)
        if options.injected:
            return command_injected(options.config)
        if options.cancel is not None:
            return command_cancel(options.config, options.cancel)
        if options.setup:
            return command_setup(options.config)
        if options.show_config:
            return command_show_config(options.config)
    except OSError as error:
        hint = " Try again with sudo." if isinstance(error, PermissionError) else ""
        print(f"Can't use {options.config}: {error.strerror}.{hint}", file=sys.stderr)
        return 1
    return command_send(options.config)


if __name__ == "__main__":
    sys.exit(main())

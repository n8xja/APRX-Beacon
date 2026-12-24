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
    aprx_beacon.py --show-config   print a <beacon> block for aprx.conf

How aprx treats an exec beacon (aprx 2.9, beacon.c), which shapes this script:
  * It passes no arguments, so a run without switches has to mean "send".
  * It discards stderr, so problems are reported through syslog.
  * It waits for a newline.  If the program ends without printing one, aprx
    sends nothing and runs it again about every 10 seconds.  An empty line
    means "nothing this time", so every run must print at least that.
  * With one beacon line it waits 80 to 100 percent of cycle-size between runs.
"""

import argparse
import json
import os
import re
import sys
import syslog
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

DEFAULT_CONFIG = "/etc/aprx-beacons.conf"
DEFAULT_SAVE_FILE = "/var/lib/aprx-beacon/state.json"
OLD_COUNTER_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".beacon_counter")

AVERAGE_GAP = 0.9        # aprx waits 80-100% of cycle-size, so 90% on average
ENDING_SOON_DAYS = 7
LOOK_AHEAD_DAYS = 400    # long enough to see every yearly beacon once
MAX_TEXT = 200           # aprx discards lines longer than its 254 byte buffer

# Longest text the APRS specification allows after each type's fixed part.
TEXT_LIMITS = {"position": 43, "object": 43, "status": 62, "bulletin": 67}
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PLACEHOLDERS = ("countdown", "count", "utc")

SETTING_KEYS = {"interval", "lat", "lon", "symbol", "save_file"}
BEACON_KEYS = {"active", "type", "text", "weight", "start", "stop", "days", "event",
               "default", "name", "lat", "lon", "symbol"}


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
    start: object = None      # a date, or (month, day) when it repeats yearly
    stop: object = None
    days: tuple = ()          # weekday numbers, Monday is 0
    event: tuple = None       # (first day, last day), each like start and stop
    default: bool = False
    label: str = ""           # object name or bulletin address
    lat: str = ""
    lon: str = ""
    symbol: str = ""


@dataclass
class Config:
    interval: int = 600
    save_file: str = DEFAULT_SAVE_FILE
    beacons: list = field(default_factory=list)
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
        raise ConfigError("can only use braces for {countdown}, {count} and {utc}")
    return value


def parse_save_file(value):
    if not value.startswith("/"):
        raise ConfigError(f"should be a full path that starts with /, not '{value}'")
    if value.endswith("/") or os.path.isdir(value):
        return os.path.join(value, os.path.basename(DEFAULT_SAVE_FILE))
    return value


PARSERS = {
    "active": parse_yes_no, "default": parse_yes_no, "text": parse_text,
    "weight": parse_weight, "start": parse_day, "stop": parse_day,
    "days": parse_weekdays, "event": parse_event, "interval": parse_interval,
    "lat": parse_lat, "lon": parse_lon, "symbol": parse_symbol,
    "save_file": parse_save_file, "type": str.lower, "name": str,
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


def parse_values(name, values, allowed, errors):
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
    if beacon.type not in TEXT_LIMITS:
        raise ConfigError(f"type should be position, status, bulletin or object, "
                          f"not '{beacon.type}'")
    if not beacon.text and beacon.type in ("status", "bulletin"):
        raise ConfigError("needs a text line")
    if "{countdown}" in beacon.text and not beacon.event:
        raise ConfigError("uses {countdown}, so it needs an event date")

    start, stop = beacon.start, beacon.stop
    if (start and stop and isinstance(start, date) != isinstance(stop, date)):
        raise ConfigError("start and stop both need a year, or neither")
    if (isinstance(start, tuple) or isinstance(stop, tuple)) and not (start and stop):
        raise ConfigError("a yearly date needs both start and stop; for one day, use it for both")
    if isinstance(start, date) and stop and stop < start:
        raise ConfigError("stops before it starts")
    # Without a stop date, a beacon for a one-time event ends with the event.
    if not stop and beacon.event and isinstance(beacon.event[1], date):
        beacon.stop = beacon.event[1]
        if start and beacon.stop < start:
            raise ConfigError("starts after its event is over")

    if beacon.type in ("position", "object"):
        for key in ("lat", "lon", "symbol"):
            if not getattr(beacon, key):
                setattr(beacon, key, settings.get(key, ""))
            if not getattr(beacon, key):
                raise ConfigError(f"needs {key}, here or in [settings]")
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
            settings, _ = parse_values(name, values, SETTING_KEYS, config.errors)
            break
    config.interval = settings.get("interval", config.interval)
    config.save_file = settings.get("save_file", config.save_file)

    for name, line, values, ok in sections:
        if name.lower() == "settings":
            continue
        parsed, values_ok = parse_values(name, values, BEACON_KEYS, config.errors)
        if ok and values_ok:
            try:
                beacon = build_beacon(name, line, parsed, settings)
                if beacon.default and any(other.default for other in config.beacons):
                    raise ConfigError("only one beacon can be the default")
                config.beacons.append(beacon)
                continue
            except ConfigError as error:
                config.errors.append((line, f"[{name}] {error}"))
        config.skipped.append(name)
    config.errors.sort()
    return config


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


def window(beacon, day):
    """The start/stop range that contains this day, or None if it is outside."""
    if not beacon.start and not beacon.stop:
        return date.min, date.max
    first, last = beacon.start or date.min, beacon.stop or date.max
    for begin, end in occurrences(first, last, day):
        if begin <= day <= end:
            return begin, end
    return None


def is_scheduled(beacon, day):
    if beacon.default:
        return False
    return window(beacon, day) is not None and (not beacon.days or day.weekday() in beacon.days)


def next_scheduled(beacon, day):
    if isinstance(beacon.start, date):
        day = max(day, beacon.start)
    for offset in range(LOOK_AHEAD_DAYS):
        if is_scheduled(beacon, day + timedelta(offset)):
            return day + timedelta(offset)
    return None


def days_away(count):
    return {0: "today", 1: "tomorrow", -1: "yesterday"}.get(
        count, f"in {count} days" if count > 0 else f"{-count} days ago")


def countdown(beacon, day):
    ranges = occurrences(*beacon.event, day)
    if any(first <= day <= last for first, last in ranges):
        return "today"
    past = [last for _, last in ranges if last < day]
    coming = [first for first, _ in ranges if first > day]
    if past and coming:
        # A yearly event that is just over: say "2 days ago" while this year's
        # run of the beacon lasts, not "in 363 days".
        begin, end = window(beacon, day) or (date.max, date.max)
        if beacon.start and past[-1] >= begin and coming[0] > end:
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


def beacons_on_air(config, day):
    on_air = [b for b in config.beacons if b.active and is_scheduled(b, day)]
    return on_air or [b for b in config.beacons if b.active and b.default]


def advance(config, state, when):
    """Pick the beacon for this time; return (beacon or None, state after it).

    Smooth weighted round robin: each beacon earns its weight as credit every
    turn, the one with the most credit goes out, and it pays back the total.
    A weight of 2 airs twice as often, spread out instead of back to back.
    Sending and --next both use this, which is why the preview is exact.
    """
    on_air = beacons_on_air(config, datetime.fromtimestamp(when).date())
    if not on_air:
        return None, state
    weights = {b.name.lower(): b.weight for b in on_air}
    old = state.credits if state.weights == weights else {}
    credits = {name: old.get(name, 0) + weight for name, weight in weights.items()}
    chosen = max(on_air, key=lambda b: (credits[b.name.lower()], b.name.lower() != state.last))
    credits[chosen.name.lower()] -= sum(weights.values())
    return chosen, State(state.count + 1, chosen.name.lower(), when, weights, credits)


def advance_by_clock(config, state, when):
    """Pick by the time of day, for when the place in the rotation can't be saved."""
    on_air = beacons_on_air(config, datetime.fromtimestamp(when).date())
    turn = int(when / (config.interval * AVERAGE_GAP)) % (sum(b.weight for b in on_air) or 1)
    chosen, step = None, State()
    for _ in range(turn + 1):
        chosen, step = advance(config, step, when)
    return chosen, State(state.count + 1)


def fill_text(beacon, count, when):
    text = beacon.text
    if beacon.event:
        text = text.replace("{countdown}",
                            countdown(beacon, datetime.fromtimestamp(when).date()))
    utc = datetime.fromtimestamp(when, timezone.utc)
    return text.replace("{count}", f"{count:06d}").replace("{utc}", f"{utc:%Y-%m-%d %H:%Mz}")


def packet(beacon, count, when):
    """The APRS information field for this beacon."""
    text = fill_text(beacon, count, when)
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

def load_state(path):
    """Return (state, problem or None).  A missing file is a normal first run."""
    problem = None
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        return State(count=int(data["count"]), last=str(data["last"]),
                     last_time=float(data["last_time"]),
                     weights={str(k): int(v) for k, v in data["weights"].items()},
                     credits={str(k): int(v) for k, v in data["credits"].items()}), None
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
# Commands
# --------------------------------------------------------------------------

def log(message):
    syslog.syslog(syslog.LOG_WARNING, message)
    print(message, file=sys.stderr)


def next_packet(path):
    """Advance the rotation and return what to send, or "" for nothing."""
    try:
        config = load_config(path)
    except OSError as error:
        log(f"can't read {path}: {error.strerror}; nothing sent")
        return ""
    for number, message in config.errors:
        log(f"{path} line {number}: {message}")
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
    return packet(beacon, new_state.count, now)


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


def describe(beacon, today):
    """Return (heading, detail) for the beacon's place in the status lists."""
    if not beacon.active:
        return "Turned off", ""
    if beacon.default:
        return "Default", "sent only when nothing else is active"
    begin_end = window(beacon, today)
    upcoming = next_scheduled(beacon, today)
    if upcoming == today:
        notes = [f"weight {beacon.weight}"]
        if beacon.days:
            notes.append("on " + ", ".join(WEEKDAYS[d].capitalize() for d in beacon.days))
        if begin_end[1] != date.max:
            notes.append(f"last day {format_day(begin_end[1], today)}")
            if (begin_end[1] - today).days <= ENDING_SOON_DAYS:
                notes.append("ENDING SOON")
        return "On the air today", "; ".join(notes)
    if upcoming:
        return "Waiting", f"next on {format_day(upcoming, today)}"
    if isinstance(beacon.stop, date) and beacon.stop < today:
        return "Expired", f"last day was {format_day(beacon.stop, today)}"
    return "Waiting", "no matching day in the next year"


def command_next(path, count):
    config = load_config(path)
    state, problem = load_state(config.save_file)
    now = time.time()
    today = datetime.fromtimestamp(now).date()
    gap = config.interval * AVERAGE_GAP

    print(f"Now: {format_time(now)}")
    if problem:
        print(f"Note: {problem}")
    if 0 < state.last_time <= now:
        print(f"Last sent: {format_time(state.last_time)}  {state.last}")
        if now - state.last_time > 2 * config.interval:
            print(f"Note: that is longer ago than expected. Is aprx running, "
                  f"and can it write {config.save_file}?")
        when = max(now, state.last_time + gap)
    else:
        print("Last sent: nothing yet")
        when = now

    print(f"\nNext {count} (the order is exact, the times are estimates):")
    width = max([len(b.name) for b in config.beacons], default=0)
    for number in range(1, count + 1):
        beacon, state = advance(config, state, when)
        if beacon is None:
            print(f"{number:4}  {format_time(when)}  (nothing is active, so nothing is sent)")
        else:
            print(f"{number:4}  {format_time(when)}  {beacon.name:<{width}}  "
                  f"{fill_text(beacon, state.count, when)}")
        when += gap

    groups = {}
    for beacon in config.beacons:
        heading, detail = describe(beacon, today)
        groups.setdefault(heading, []).append((beacon.name, detail))
    for heading in ("On the air today", "Default", "Waiting", "Expired", "Turned off"):
        if heading in groups:
            print(f"\n{heading}:")
            for name, detail in groups[heading]:
                print(f"  {name:<{width}}  {detail}".rstrip())
    if config.errors:
        print("\nThe config file has mistakes. Run --check to see them.")
        if config.skipped:
            print(f"Skipped until fixed: {', '.join(config.skipped)}")
    return 0


def text_warnings(beacon, days, now):
    limit = TEXT_LIMITS[beacon.type]
    texts = [fill_text(beacon, 999999, now + 86400 * offset) for offset in days]
    longest = max(texts, key=len)
    if len(longest) > limit:
        yield (f"text can be {len(longest)} characters; APRS allows {limit} for a "
               f"{beacon.type}, so some radios may cut it off: {longest}")
    if re.search(r"[|~]", beacon.text):
        yield "text contains | or ~, which APRS reserves for other uses"
    if not beacon.text.isascii():
        yield "text contains characters some radios can't show, such as curly quotes"


def command_check(path):
    config = load_config(path)
    now = time.time()
    today = datetime.fromtimestamp(now).date()
    warnings = []

    for beacon in config.beacons:
        status = describe(beacon, today)[0].lower()
        print(f"[{beacon.name}] {beacon.type}, {status}\n    {packet(beacon, 1, now)}")
        days = [n for n in range(LOOK_AHEAD_DAYS)
                if is_scheduled(beacon, today + timedelta(n))] or [0]
        warnings += [f"line {beacon.line}: [{beacon.name}] {message}"
                     for message in text_warnings(beacon, days, now)]
        if beacon.default and (beacon.start or beacon.stop or beacon.days):
            warnings.append(f"line {beacon.line}: [{beacon.name}] is the default, "
                            f"so its dates are ignored")
    if not any(b.default and b.active for b in config.beacons):
        warnings.append("there is no active default beacon, so nothing is sent when "
                        "no other beacon is active")
    for offset in range(LOOK_AHEAD_DAYS):
        day = today + timedelta(offset)
        on_air = beacons_on_air(config, day)
        if on_air and not any(b.type == "position" for b in on_air):
            warnings.append(f"on some days, first on {format_day(day, today)}, your station's "
                            f"position is not sent: only {', '.join(b.name for b in on_air)}")
            break

    print(f"\nCounter and rotation are saved in {config.save_file}")
    if not can_save(config.save_file):
        if os.geteuid() == 0:
            warnings.append(f"{config.save_file} can't be written; see save_file in [settings]")
        else:
            print("    You can't write there, but aprx normally runs as root. "
                  "Use sudo with --check to test that.")
    for message in warnings:
        print(f"Warning: {message}")
    for number, message in config.errors:
        print(f"MISTAKE: line {number}: {message}")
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
            heading, detail = describe(beacon, date.today())
            print(f"{heading}: {detail}")
    if name in config.skipped:
        print("It has a mistake in the config file, so it can't be sent. Run --check.")
    return 0


def command_show_config(path):
    minutes, seconds = divmod(load_config(path).interval, 60)
    cycle = (f"{minutes}m" if minutes else "") + (f"{seconds}s" if seconds else "")
    print(f"""\
# For /etc/aprx.conf. Set "via" to the path you want, or leave out
# "via WIDE1-1,WIDE2-1" to send without digipeating.
<beacon>
    cycle-size  {cycle}
    beacon via WIDE1-1,WIDE2-1 exec {os.path.abspath(__file__)}
</beacon>""")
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
    options = parser.parse_args(arguments)

    try:
        if options.next:
            return command_next(options.config, options.next)
        if options.check:
            return command_check(options.config)
        if options.on or options.off:
            return command_switch(options.config, options.on or options.off, bool(options.on))
        if options.show_config:
            return command_show_config(options.config)
    except OSError as error:
        hint = " Try again with sudo." if isinstance(error, PermissionError) else ""
        print(f"Can't use {options.config}: {error.strerror}.{hint}", file=sys.stderr)
        return 1
    return command_send(options.config)


if __name__ == "__main__":
    sys.exit(main())

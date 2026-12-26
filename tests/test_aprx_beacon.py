"""Run with: python3 -m unittest discover tests"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from datetime import datetime, timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "aprx_beacon.py")
sys.path.insert(0, ROOT)
import aprx_beacon as ab  # noqa: E402

SETTINGS = """[settings]
interval = 10m
lat = 3821.90N
lon = 08145.30W
symbol = I#
"""


def read(path):
    with open(path, encoding="utf-8") as file:
        return file.read()


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.path = os.path.join(self.dir, "beacons.conf")
        self.inject_folder = os.path.join(self.dir, "saved", "injected")
        self.save_file = os.path.join(self.dir, "saved", "state.json")
        zone = mock.patch.dict(os.environ, TZ="America/New_York")
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        ab.take_reading.cache_clear()
        for name, value in (("OLD_COUNTER_FILE", os.path.join(self.dir, "old")),
                            ("DEFAULT_APRX_CONF", os.path.join(self.dir, "aprx.conf")),
                            ("syslog", mock.Mock())):
            patch = mock.patch.object(ab, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, text, settings=SETTINGS, save_file=None):
        with open(self.path, "w", encoding="utf-8") as file:
            file.write(f"{settings}save_file = {save_file or self.save_file}\n"
                       f"inject_folder = {self.inject_folder}\n{text}")

    def load(self, text):
        self.write(text)
        return ab.load_config(self.path)

    def beacon(self, text):
        config = self.load("[b]\n" + text)
        self.assertEqual(config.errors, [])
        return config.beacons[0]

    def run_main(self, *arguments, now=None):
        """Return (exit status, stdout, stderr)."""
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(ab.time, "time", return_value=now or time.time()):
            status = ab.main(["--config", self.path, *arguments])
        out.flush()
        return status, out.buffer.getvalue().decode(), err.getvalue()


def at(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()


class Schedule(Base):
    def test_one_time_range_includes_both_ends(self):
        b = self.beacon("text = x\nstart = 2027-03-01\nstop = 2027-03-03")
        on = [d for d in range(1, 6) if ab.is_scheduled(b, datetime(2027, 3, d))]
        self.assertEqual(on, [1, 2, 3])
        self.assertFalse(ab.is_scheduled(b, datetime(2027, 2, 28)))

    def test_yearly_range_across_new_year(self):
        b = self.beacon("text = x\nstart = 12-20\nstop = 01-01")
        for day, expected in ((datetime(2026, 12, 19), False), (datetime(2026, 12, 20), True),
                              (datetime(2026, 12, 31), True), (datetime(2027, 1, 1), True),
                              (datetime(2027, 1, 2), False), (datetime(2027, 12, 25), True)):
            self.assertEqual(ab.is_scheduled(b, day), expected, day)

    def test_weekly(self):
        b = self.beacon("text = x\ndays = Thu, sunday")
        on = [d for d in range(21, 28) if ab.is_scheduled(b, datetime(2026, 12, d))]
        self.assertEqual(on, [24, 27])

    def test_one_time_event_without_stop_ends_with_the_event(self):
        b = self.beacon("text = x {countdown}\nevent = 2027-06-12")
        self.assertTrue(ab.is_scheduled(b, datetime(2027, 6, 12)))
        self.assertFalse(ab.is_scheduled(b, datetime(2027, 6, 13)))

    def test_countdown_wording(self):
        b = self.beacon("text = {countdown}\nstop = 2027-05-30\n"
                        "event = 2027-05-21 to 2027-05-23")
        for day, expected in ((9, "in 12 days"), (19, "in 2 days"), (20, "tomorrow"),
                              (21, "today"), (22, "today"), (23, "today"),
                              (24, "yesterday"), (25, "2 days ago")):
            self.assertEqual(ab.countdown(b, datetime(2027, 5, day)), expected)

    def test_yearly_countdown(self):
        b = self.beacon("text = {countdown}\nstart = 12-20\nstop = 01-01\nevent = 12-25")
        for day, expected in ((datetime(2026, 12, 24), "tomorrow"), (datetime(2026, 12, 25), "today"),
                              (datetime(2026, 12, 27), "2 days ago"),
                              (datetime(2027, 1, 1), "7 days ago")):
            self.assertEqual(ab.countdown(b, day), expected)
        before = self.beacon("text = {countdown}\nstart = 07-01\nstop = 07-03\nevent = 07-04")
        self.assertEqual(ab.countdown(before, datetime(2027, 7, 1)), "in 3 days")

    def test_leap_day(self):
        b = self.beacon("text = {countdown}\nevent = 02-29")
        self.assertEqual(ab.countdown(b, datetime(2027, 2, 28)), "today")
        self.assertEqual(ab.countdown(b, datetime(2028, 2, 28)), "tomorrow")

    def test_day_changes_at_local_midnight_and_stamp_is_utc(self):
        b = self.beacon("text = {countdown} {utc}\nevent = 2027-05-21")
        # 21:00 on the 20th in New York is already the 21st in UTC.
        self.assertEqual(ab.fill_text(b, 1, at("2027-05-20 21:00")),
                         "tomorrow 2027-05-21 01:00z")


    def test_times(self):
        b = self.beacon("text = x\nstart = 2026-12-26 09:00\nstop = 2026-12-26 14:30")
        for clock, expected in ((8, 59), False), ((9, 0), True), ((14, 29), True), \
                ((14, 30), False):
            self.assertEqual(ab.is_scheduled(b, datetime(2026, 12, 26, *clock)), expected, clock)
        yearly = self.beacon("text = x\nstart = 12-31 18:00\nstop = 01-01 02:00")
        for when, expected in ((datetime(2026, 12, 31, 17), False),
                               (datetime(2027, 1, 1, 1), True), (datetime(2027, 1, 1, 2), False),
                               (datetime(2027, 12, 31, 18), True)):
            self.assertEqual(ab.is_scheduled(yearly, when), expected, when)

    def test_hours(self):
        b = self.beacon("text = x\ndays = Tue\nhours = 17:00-20:00")
        self.assertEqual(ab.next_scheduled(b, datetime(2026, 12, 26, 3)),
                         datetime(2026, 12, 29, 17))
        self.assertFalse(ab.is_scheduled(b, datetime(2026, 12, 29, 20)))
        self.assertEqual(ab.next_scheduled(b, datetime(2026, 12, 29, 20)),
                         datetime(2027, 1, 5, 17))

    def test_hours_past_midnight_belong_to_the_day_they_began(self):
        b = self.beacon("text = x\ndays = Fri\nhours = 22:00-02:00")
        on = [hour for hour in range(72)
              if ab.is_scheduled(b, datetime(2026, 12, 25) + timedelta(hours=hour))]
        self.assertEqual(on, [22, 23, 24, 25])
        until_midnight = self.beacon("text = x\nhours = 22:00-24:00")
        self.assertTrue(ab.is_scheduled(until_midnight, datetime(2026, 12, 25, 23, 59)))
        self.assertFalse(ab.is_scheduled(until_midnight, datetime(2026, 12, 25, 0, 0)))


class Rotation(Base):
    THREE = "[a]\ntext = a\nweight = 3\n[b]\ntext = b\nweight = 2\n[c]\ntext = c\n"

    def names(self, config, turns, state=None, when=None):
        state = state or ab.State()
        result = []
        for _ in range(turns):
            beacon, state = ab.advance(config, state, when or at("2026-12-24 12:00"))
            result.append(beacon and beacon.name)
        return result

    def test_weights_are_exact_in_every_cycle(self):
        names = self.names(self.load(self.THREE), 60)
        for start in range(0, 60, 6):
            self.assertEqual(Counter(names[start:start + 6]), {"a": 3, "b": 2, "c": 1})

    def test_default_only_when_nothing_else_is_active(self):
        config = self.load("[d]\ntext = d\ndefault = yes\n[t]\ntext = t\ndays = Thu\n")
        self.assertEqual(self.names(config, 3), ["t"] * 3)
        self.assertEqual(self.names(config, 3, when=at("2026-12-25 00:00")), ["d"] * 3)

    def test_newly_active_beacon_does_not_take_over(self):
        config = self.load("[a]\ntext = a\n[b]\ntext = b\n[t]\ntext = t\ndays = Thu\n")
        state = ab.State()
        for _ in range(7):
            _, state = ab.advance(config, state, at("2026-12-23 12:00"))
        names = Counter(self.names(config, 30, state))
        self.assertEqual(sum(names.values()), 30)
        for name in "abt":
            self.assertAlmostEqual(names[name], 10, delta=1)

    def test_light_beacon_still_airs_when_the_mix_keeps_changing(self):
        state, names = ab.State(), []
        mixes = [self.load(f"[a]\ntext = a\nweight = 5\n[b]\ntext = b\n[x]\ntext = x\n"
                           f"active = {active}\n") for active in ("yes", "no")]
        for turn in range(70):
            beacon, state = ab.advance(mixes[turn % 2], state, at("2026-12-24 12:00"))
            names.append(beacon.name)
        self.assertGreaterEqual(names.count("b"), 7)


class Packets(Base):
    def test_formats(self):
        when = datetime(2026, 12, 24, 17, 5).astimezone().timestamp()
        cases = {
            "type = position\ntext = Hi": "!3821.90NI08145.30W#Hi",
            "type = status\ntext = Hi #{count}": ">Hi #000007",
            "type = bulletin\ntext = Hi": ":BLN1     :Hi",
            "type = bulletin\nname = bln2WX\ntext = Hi": ":BLN2WX   :Hi",
            "type = object\nname = HAMFEST\nlat = 3820.00N\nsymbol = /E\ntext = Hi":
                ";HAMFEST  *242205z3820.00N/08145.30WEHi",
        }
        for text, expected in cases.items():
            self.assertEqual(ab.packet(self.beacon(text), ab.State(count=7), when), expected)


class ConfigFile(Base):
    def test_sample_file_has_no_mistakes(self):
        config = ab.load_config(os.path.join(ROOT, "aprx-beacons.conf"))
        self.assertEqual((config.errors, config.skipped), ([], []))

    def test_mistake_skips_only_its_beacon(self):
        for bad in ("txt = x", "text = {when}", "text = {countdown}", "start = 13-01\nstop = 13-02",
                    "start = 12-20", "start = 2027-01-02\nstop = 2027-01-01", "days = Thx",
                    "weight = 0", "active = maybe", "type = item", "type = object",
                    "type = bulletin\ntext = x\nname = NWS1", "lat = 38.365N", "lat = 3861.90N",
                    "symbol = ##", "text = a\ntext = b", "nonsense", "event = 2027-01-01 to 01-02",
                    "text = " + "x" * 201,
                    "start = 2027-01-01 25:00", "hours = 5-6", "hours = 05:00-05:00",
                    "start = 2027-01-01 10:00\nstop = 2027-01-01 09:00", "values = disk",
                    "type = telemetry", "type = telemetry\nvalues = wind"):
            config = self.load(f"[bad]\n{bad}\n[good]\ntext = ok\n")
            self.assertEqual([b.name for b in config.beacons], ["good"], bad)
            self.assertEqual(config.skipped, ["bad"], bad)
            self.assertTrue(config.errors, bad)

    def test_line_numbers(self):
        config = self.load("[b]\nweight = x\n")
        self.assertEqual([line for line, _ in config.errors], [9])

    def test_comments_and_quotes(self):
        b = self.beacon('weight = 2   # twice\ntext = "Net #1 # tonight"')
        self.assertEqual((b.weight, b.text), (2, "Net #1 # tonight"))

    def test_interval(self):
        self.assertEqual([ab.parse_interval(v) for v in ("10m", "1h30m", "90")], [600, 5400, 90])

    def test_check(self):
        self.write("[b]\ntype = status\ntext = " + "x" * 63 + "\n")
        status, out, _ = self.run_main("--check")
        self.assertEqual(status, 0)
        for expected in ("63 characters", "no active default", "position is not sent"):
            self.assertIn(expected, out)
        self.write("[b]\nweight = x\n")
        self.assertEqual(self.run_main("--check")[0], 1)


class Commands(Base):
    BEACONS = ("[fill]\ntext = fill\ndefault = yes\n[a]\ntext = a {count}\nweight = 2\n"
               "[t]\ntext = t {countdown}\ndays = Thu\nevent = 2027-01-01\n[c]\ntext = c\n")

    def test_preview_matches_what_is_sent(self):
        """Across midnight, when the weekly beacon goes off the air."""
        self.write(self.BEACONS)
        start = at("2026-12-24 22:00")
        self.run_main(now=start)
        before = read(self.save_file)
        _, out, _ = self.run_main("--next", "30", now=start + 1)
        self.assertEqual(read(self.save_file), before)
        rows = [line.split(None, 6) for line in out.split("estimates):\n")[1].splitlines()[:30]]
        self.assertEqual(len({row[3] for row in rows}), 2)
        for turn, row in enumerate(rows, 1):
            _, sent, _ = self.run_main(now=start + turn * 540)
            self.assertEqual(sent, f"!3821.90NI08145.30W#{row[6]}\n")

    def test_nothing_to_send_still_prints_a_newline(self):
        self.write("[a]\ntext = a\nactive = no\n")
        self.assertEqual(self.run_main()[:2], (1, "\n"))
        os.unlink(self.path)
        self.assertEqual(self.run_main()[:2], (1, "\n"))
        self.write(self.BEACONS)
        with mock.patch.object(ab, "advance", side_effect=RuntimeError("bug")):
            self.assertEqual(self.run_main()[:2], (1, "\n"))

    def test_on_and_off_change_only_the_active_line(self):
        text = "# top\n[a]\nactive   = yes  # note\ntext = a\n\n[b]\ntext = b\n"
        self.write(text)
        os.chmod(self.path, 0o640)
        original = read(self.path)
        self.assertEqual(self.run_main("--off", "A")[0], 0)
        self.assertEqual(read(self.path), original.replace("= yes", "= no"))
        self.run_main("--on", "a")
        self.assertEqual(read(self.path), original)
        self.run_main("--off", "b")
        self.assertEqual(read(self.path), original.replace("[b]\n", "[b]\nactive = no\n"))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o640)
        status, _, err = self.run_main("--off", "zzz")
        self.assertEqual(status, 1)
        self.assertIn("a, b", err)


APRX_CONF = """mycall N0CALL-1
<interface>
  callsign $mycall
</interface>
<beacon>
  cycle-size 1h
  beacon via WIDE2-1 comment "other section"
</beacon>
<beacon>
  cycle-size 5m
#  beacon via WIDE1-1 exec /usr/local/bin/aprx_beacon.py
  beacon via WIDE1-1,WIDE2-1 \\
     exec /usr/local/bin/aprx_beacon.py
</beacon>
"""


class AprxConf(Base):
    def conf(self, *changes):
        text = APRX_CONF
        for old, new in changes:
            self.assertIn(old, text)
            text = text.replace(old, new)
        with open(ab.DEFAULT_APRX_CONF, "w", encoding="utf-8") as file:
            file.write(text)
        return ab.read_aprx_conf(ab.DEFAULT_APRX_CONF)

    def test_cycle_and_callsign(self):
        conf = self.conf()
        self.assertEqual((conf.interval, conf.callsign, conf.via, conf.lat),
                         (300, "N0CALL-1", "WIDE1-1,WIDE2-1", ""))
        self.assertEqual(self.conf(("  cycle-size 5m\n", "")).interval, 1200)
        self.assertEqual(self.conf(("callsign $mycall", "callsign n0call-7")).callsign, "N0CALL-7")
        self.assertEqual(self.conf(("callsign $mycall", "ax25-device N0CALL-7")).callsign,
                         "N0CALL-7")
        self.assertEqual(self.conf(("beacon via WIDE1-1,", "beacon srccall N0CALL-9 via X,"))
                         .callsign, "N0CALL-9")
        self.assertIsNone(self.conf(("exec /usr/local/bin/aprx_beacon.py", "comment x")).interval)
        missing = ab.read_aprx_conf("/nonexistent")
        self.assertEqual((missing.interval, missing.callsign), (None, ""))
        self.assertIn("can't read", missing.problem)

    def test_position(self):
        myloc = ("mycall", "myloc lat 4000.00n lon 08300.00w\nmycall")
        self.assertEqual(self.conf(myloc).lat, "4000.00N")
        self.write("[a]\ntext = a\n", settings="[settings]\nsymbol = I#\n")
        self.assertEqual(self.run_main()[1], "!4000.00NI08300.00W#a\n")
        self.assertIn("4000.00N 08300.00W, from myloc", self.run_main("--check")[1])
        self.write("[a]\ntext = a\n")     # its own position wins
        self.assertEqual(self.run_main()[1], "!3821.90NI08145.30W#a\n")
        self.assertIn("but myloc in", self.run_main("--check")[1])
        self.conf(("mycall", "myloc lat 3821.90N lon 08145.30W\nmycall"))
        self.assertIn("You can delete lat and lon", self.run_main("--check")[1])
        for bad in ("lat ddmm.mmN lon dddmm.mmE", "lat 3821.90N", "lat 3821.90N lon", ""):
            self.assertEqual(self.conf(("mycall", f"myloc {bad}\nmycall")).lon, "", bad)

    def test_warns_about_telemetry_from_aprx_itself(self):
        self.write("[t]\ntype = telemetry\n")
        self.conf()
        self.assertIn("telem-to-is false", self.run_main("--check")[1])
        self.conf(("callsign $mycall", "callsign $mycall\n  telem-to-is false"))
        self.assertNotIn("telem-to-is", self.run_main("--check")[1])
        subif = "<kiss-subif 0>\n callsign N0CALL-1\n telem-to-is no\n</kiss-subif>"
        self.assertFalse(self.conf(("callsign $mycall", subif)).own_telemetry)

    def test_show_config_uses_the_path_in_use(self):
        self.conf(("via WIDE1-1,WIDE2-1", "via WIDE2-1"))
        self.write("[a]\ntext = a\n")
        self.assertIn("beacon via WIDE2-1 exec", self.run_main("--show-config")[1])

    def test_aprx_conf_wins_over_interval(self):
        self.assertEqual(self.load("[a]\ntext = a\n").interval, 600)
        self.conf()
        config = self.load("[a]\ntext = a\n")
        self.assertEqual((config.interval, config.callsign), (300, "N0CALL-1"))


class Injected(Base):
    CONF = "[a]\ntext = a\ndefault = yes\n[b]\ntext = b\ndays = Sat\n"

    def setUp(self):
        super().setUp()
        self.now = at("2026-12-26 12:00")

    def inject(self, label, *options, status=0, now=None, text="hello", length="1h"):
        result = self.run_main("--inject", label, "--text", text, "--for", length, *options,
                               now=now or self.now)
        self.assertEqual(result[0], status, result)
        return result[1] + result[2]

    def sent(self, turn):
        """The text that goes out, without the part that depends on the type."""
        return re.split("[:>#]", self.run_main(now=self.now + turn * 540)[1].strip())[-1]

    def test_goes_first_in_order_then_shares_by_weight(self):
        self.write(self.CONF)
        self.sent(0)
        self.inject("one", "--weight", "3", text="inj one", length="1d")
        self.inject("two", text="inj two", length="1d", now=self.now + 1)
        sent = [self.sent(turn) for turn in range(1, 41)]
        self.assertEqual(sent[:2], ["inj one", "inj two"])
        counts = Counter(sent)
        self.assertAlmostEqual(counts["inj one"], 24, delta=2)
        self.assertAlmostEqual(counts["inj two"], 8, delta=2)

    def test_preview_matches_through_expiry(self):
        self.write(self.CONF)
        self.inject("one", "--weight", "5", "--type", "status")
        _, out, _ = self.run_main("--next", "20", now=self.now)
        rows = out.split("estimates):\n")[1].splitlines()[:20]
        sent = [self.sent(turn) for turn in range(20)]
        self.assertIn("hello", sent)
        self.assertNotIn("hello", sent[7:])
        for row, line in zip(rows, sent):
            self.assertTrue(row.endswith(f"  {line}"), (row, line))
        self.assertEqual(os.listdir(self.inject_folder), [])

    def test_repeating_extends_and_new_text_goes_first_again(self):
        self.write(self.CONF)
        self.inject("one", text="inj one")
        self.assertEqual(self.sent(0), "inj one")
        self.assertIn("Extended", self.inject("ONE", text="inj one", now=self.now + 60))
        self.assertNotEqual(self.sent(1), "inj one")
        self.assertIn("Replaced", self.inject("one", text="changed", now=self.now + 600))
        self.assertEqual(self.sent(2), "changed")

    def test_does_not_displace_the_default(self):
        self.write("[a]\ntext = default\ndefault = yes\n")
        self.inject("one")
        self.assertEqual({self.sent(turn) for turn in range(4)}, {"hello", "default"})

    def test_same_label_as_a_config_beacon(self):
        self.write(self.CONF)
        self.inject("b", text="inj one")
        self.assertEqual({self.sent(turn) for turn in range(4)}, {"inj one", "b"})

    def test_mistakes(self):
        self.write(self.CONF)
        for label, options in (("../x", {}), ("", {}), ("x", {"length": "soon"}),
                               ("x", {"length": "900d"}), ("x", {"text": "a\n>b"}),
                               ("x", {"text": "{x}"}), ("x", {"text": ""})):
            self.assertIn("Not injected", self.inject(label, status=1, **options))
        self.assertIn("Not injected", self.inject("x", "--weight", "0", status=1))
        self.assertIn("Not injected", self.inject("x", "--type", "object", status=1))
        self.assertFalse(os.path.exists(self.inject_folder))

    def test_list_and_cancel(self):
        self.write(self.CONF)
        self.inject("one", "--name", "BLN2")
        self.assertIn("bulletin BLN2; weight 1; until Sat 13:00 (60 min left)",
                      self.run_main("--injected", now=self.now)[1])
        self.assertIn("also uses BLN2", self.inject("two", "--name", "BLN2"))
        self.assertEqual(self.run_main("--cancel", "One", now=self.now)[0], 0)
        self.assertEqual(self.run_main("--cancel", "one", now=self.now)[0], 1)

    def test_hostile_files_are_skipped(self):
        self.write(self.CONF)
        self.inject("good")
        folder = self.inject_folder
        self.assertEqual(os.stat(folder).st_mode & 0o7777, 0o1777)
        os.symlink("/etc/passwd", f"{folder}/link.json")
        os.mkfifo(f"{folder}/fifo.json")
        os.mkdir(f"{folder}/dir.json")
        good = {"created": self.now, "until": self.now + 9999,
                "beacon": {"type": "status", "text": "x"}}
        bad = {"nan": {**good, "until": float("nan")}, "huge": {**good, "until": 1e300},
               "line": {**good, "beacon": {"text": "x\n>y"}}, "list": [1], "nested": "[" * 4000,
               "key": {**good, "beacon": {"text": "x", "default": "yes"}},
               "telemetry": {**good, "beacon": {"type": "telemetry", "text": "x"}},
               "big": {**good, "pad": "x" * 5000}}
        for name, content in bad.items():
            with open(f"{folder}/{name}.json", "w", encoding="utf-8") as file:
                file.write(content if isinstance(content, str) else json.dumps(content))
        with mock.patch.object(ab.time, "time", return_value=self.now):
            config = ab.load_config(self.path)
        self.assertEqual([b.name for b in config.injected], ["good"])
        self.assertEqual(len(config.errors), 11)
        self.assertEqual(self.sent(0), "hello")


class Telemetry(Base):
    CONF = "callsign = N0CALL-1\n[p]\ntext = p\ndefault = yes\n[t]\ntype = telemetry\n"
    VALUES = {ab.cpu_temperature: 47.3, ab.cpu_load: 12.4, ab.memory_used: 35.0,
              ab.disk_used: 60.6, ab.uptime: 12.9, ab.low_power: True}

    def setUp(self):
        super().setUp()
        self.values = dict(self.VALUES)
        patch = mock.patch.object(ab, "take_reading", side_effect=lambda f: self.values[f])
        patch.start()
        self.addCleanup(patch.stop)

    def sent(self, turns, start=0):
        lines = [self.run_main(now=at("2026-12-26 12:00") + turn * 540)[1].strip()
                 for turn in range(start, start + turns)]
        return [line for line in lines if line[0] != "!"]

    def test_definitions_then_numbers(self):
        self.write(self.CONF)
        self.assertEqual(self.sent(12), [
            ":N0CALL-1 :PARM.Temp,CPU,Mem,Disk,Up,LoPwr",
            ":N0CALL-1 :UNIT.C,%,%,%,days,yes",
            ":N0CALL-1 :EQNS.0,0.5,-40,0,1,0,0,1,0,0,1,0,0,1,0",
            ":N0CALL-1 :BITS.11111111,Raspberry Pi health",
            "T#000,175,012,035,061,012,10000000", "T#001,175,012,035,061,012,10000000"])

    def test_definitions_repeat_a_few_times_a_day(self):
        self.write(self.CONF)
        lines = self.sent(160)          # one day
        self.assertEqual(sum("PARM" in line for line in lines), 3)
        self.assertGreater(sum(line.startswith("T#") for line in lines), 60)

    def test_missing_reading_has_no_channel(self):
        self.write(self.CONF)
        self.sent(10)
        self.values.update({ab.cpu_temperature: None, ab.low_power: None})
        lines = self.sent(10, start=10)
        self.assertEqual(lines[0], ":N0CALL-1 :PARM.CPU,Mem,Disk,Up")
        self.assertEqual(lines[4], "T#001,012,035,061,012,000,00000000")

    def test_nothing_to_measure(self):
        self.write(self.CONF)
        self.values = dict.fromkeys(self.values)
        self.assertEqual(self.sent(4), [])
        self.assertIn("NOT SENT", self.run_main("--next")[1])
        self.assertEqual(self.run_main("--check")[0], 0)

    def test_preview_matches(self):
        self.write(self.CONF)
        start = at("2026-12-26 12:00")
        _, out, _ = self.run_main("--next", "130", now=start)
        rows = out.split("estimates):\n")[1].splitlines()[:130]
        for turn, row in enumerate(rows):
            line = self.run_main(now=start + turn * 540)[1].strip()
            self.assertTrue(row.endswith(line[1:].split("#p")[-1]), (row, line))

    def test_unwritable_save_file(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        self.write(self.CONF, save_file=blocker + "/state.json")
        lines = self.sent(80)
        self.assertEqual(len({line for line in lines if line[0] == ":"}), 4)
        self.assertGreater(len({line for line in lines if line[0] == "T"}), 20)

    def test_text(self):
        self.values[ab.disk_used] = None
        b = self.beacon("text = Up {uptime}, {cpu_temp}, {disk}")
        self.assertEqual(ab.fill_text(b, 1, 0), "Up 12d 21h, 47C, n/a")

    def test_labels_fit_the_channels(self):
        for reading in ab.READINGS.values():
            self.assertLessEqual(max(len(reading.label), len(reading.unit)), 4)


class SavedState(Base):
    TWO = "[a]\ntext = a {count}\n[b]\ntext = b {count}\n"

    def test_missing_folder_is_created(self):
        self.write(self.TWO)
        self.assertEqual([self.run_main()[1][-9:] for _ in range(3)],
                         ["a 000001\n", "b 000002\n", "a 000003\n"])
        self.assertEqual(os.stat(self.save_file).st_mode & 0o777, 0o644)

    def test_save_file_can_be_a_folder(self):
        self.write(self.TWO, save_file=self.dir)
        self.run_main()
        self.assertTrue(os.path.exists(os.path.join(self.dir, "state.json")))

    def test_counter_carries_over_from_the_first_version(self):
        with open(ab.OLD_COUNTER_FILE, "w") as file:
            file.write("41")
        self.write(self.TWO)
        self.assertTrue(self.run_main()[1].endswith("a 000042\n"))

    def test_file_from_the_version_before(self):
        self.write(self.TWO)
        os.mkdir(os.path.dirname(self.save_file))
        with open(self.save_file, "w", encoding="utf-8") as file:
            json.dump({"count": 6, "last": "a", "last_time": 1.5, "weights": {"a": 1, "b": 1},
                       "credits": {"a": -1, "b": 1}}, file)
        self.assertTrue(self.run_main()[1].endswith("b 000007\n"))

    def test_damaged_file(self):
        self.write(self.TWO)
        os.mkdir(os.path.dirname(self.save_file))
        for damage in ("", "{", "[]", "null", '{"count": "x"}', "\x00\x00"):
            with open(self.save_file, "w") as file:
                file.write(damage)
            status, out, _ = self.run_main()
            self.assertEqual((status, out[-9:]), (0, "a 000001\n"), damage)
            self.assertEqual(json.loads(read(self.save_file))["count"], 1)

    def test_unwritable_location_still_sends_and_still_rotates(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        self.write(self.TWO, save_file=blocker + "/state.json")
        sent = Counter()
        for turn in range(20):
            status, out, err = self.run_main(now=at("2026-12-24 12:00") + turn * 540)
            self.assertEqual(status, 0)
            self.assertIn("can't", err)
            sent[out.split("#")[1][0]] += 1
        self.assertEqual(sent, {"a": 10, "b": 10})
        self.assertEqual(self.run_main("--next")[0], 0)


class AsAprxRunsIt(Base):
    def test_bare_environment(self):
        """argv[0] is "aprx", stdin and stderr are a write-only /dev/null."""
        self.write("[a]\ntext = héllo\n")
        command = f"import runpy, sys; sys.argv = ['aprx', '--config', {self.path!r}]; " \
                  f"runpy.run_path({SCRIPT!r}, run_name='__main__')"
        with open(os.devnull, "w") as null:
            done = subprocess.run([sys.executable, "-c", command], stdin=null, stderr=null,
                                  stdout=subprocess.PIPE, env={"LANG": "C"})
        self.assertEqual(done.stdout, "!3821.90NI08145.30W#héllo\n".encode())


if __name__ == "__main__":
    unittest.main()

"""Run with: python3 -m unittest discover tests"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from datetime import date, datetime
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
        self.save_file = os.path.join(self.dir, "saved", "state.json")
        zone = mock.patch.dict(os.environ, TZ="America/New_York")
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        for name, value in (("OLD_COUNTER_FILE", os.path.join(self.dir, "old")),
                            ("syslog", mock.Mock())):
            patch = mock.patch.object(ab, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, text, settings=SETTINGS, save_file=None):
        with open(self.path, "w", encoding="utf-8") as file:
            file.write(f"{settings}save_file = {save_file or self.save_file}\n{text}")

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
        on = [d for d in range(1, 6) if ab.is_scheduled(b, date(2027, 3, d))]
        self.assertEqual(on, [1, 2, 3])
        self.assertFalse(ab.is_scheduled(b, date(2027, 2, 28)))

    def test_yearly_range_across_new_year(self):
        b = self.beacon("text = x\nstart = 12-20\nstop = 01-01")
        for day, expected in ((date(2026, 12, 19), False), (date(2026, 12, 20), True),
                              (date(2026, 12, 31), True), (date(2027, 1, 1), True),
                              (date(2027, 1, 2), False), (date(2027, 12, 25), True)):
            self.assertEqual(ab.is_scheduled(b, day), expected, day)

    def test_weekly(self):
        b = self.beacon("text = x\ndays = Thu, sunday")
        on = [d for d in range(21, 28) if ab.is_scheduled(b, date(2026, 12, d))]
        self.assertEqual(on, [24, 27])

    def test_one_time_event_without_stop_ends_with_the_event(self):
        b = self.beacon("text = x {countdown}\nevent = 2027-06-12")
        self.assertTrue(ab.is_scheduled(b, date(2027, 6, 12)))
        self.assertFalse(ab.is_scheduled(b, date(2027, 6, 13)))

    def test_countdown_wording(self):
        b = self.beacon("text = {countdown}\nstop = 2027-05-30\n"
                        "event = 2027-05-21 to 2027-05-23")
        for day, expected in ((9, "in 12 days"), (19, "in 2 days"), (20, "tomorrow"),
                              (21, "today"), (22, "today"), (23, "today"),
                              (24, "yesterday"), (25, "2 days ago")):
            self.assertEqual(ab.countdown(b, date(2027, 5, day)), expected)

    def test_yearly_countdown(self):
        b = self.beacon("text = {countdown}\nstart = 12-20\nstop = 01-01\nevent = 12-25")
        for day, expected in ((date(2026, 12, 24), "tomorrow"), (date(2026, 12, 25), "today"),
                              (date(2026, 12, 27), "2 days ago"),
                              (date(2027, 1, 1), "7 days ago")):
            self.assertEqual(ab.countdown(b, day), expected)
        before = self.beacon("text = {countdown}\nstart = 07-01\nstop = 07-03\nevent = 07-04")
        self.assertEqual(ab.countdown(before, date(2027, 7, 1)), "in 3 days")

    def test_leap_day(self):
        b = self.beacon("text = {countdown}\nevent = 02-29")
        self.assertEqual(ab.countdown(b, date(2027, 2, 28)), "today")
        self.assertEqual(ab.countdown(b, date(2028, 2, 28)), "tomorrow")

    def test_day_changes_at_local_midnight_and_stamp_is_utc(self):
        b = self.beacon("text = {countdown} {utc}\nevent = 2027-05-21")
        # 21:00 on the 20th in New York is already the 21st in UTC.
        self.assertEqual(ab.fill_text(b, 1, at("2027-05-20 21:00")),
                         "tomorrow 2027-05-21 01:00z")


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
        self.assertEqual(Counter(self.names(config, 9, state)), {"a": 3, "b": 3, "t": 3})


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
            self.assertEqual(ab.packet(self.beacon(text), 7, when), expected)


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
                    "text = " + "x" * 201):
            config = self.load(f"[bad]\n{bad}\n[good]\ntext = ok\n")
            self.assertEqual([b.name for b in config.beacons], ["good"], bad)
            self.assertEqual(config.skipped, ["bad"], bad)
            self.assertTrue(config.errors, bad)

    def test_line_numbers(self):
        config = self.load("[b]\nweight = x\n")
        self.assertEqual([line for line, _ in config.errors], [8])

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

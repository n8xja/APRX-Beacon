# APRX-Beacon

Rotating APRS beacons for the [aprx](https://github.com/PhirePhly/aprx) iGate and digipeater, made for a Raspberry Pi. aprx runs the script each time a beacon is due, and the script sends the next beacon from one config file.

- **Weighted rotation** of position, status, bulletin, object and telemetry beacons
- **Schedules** for each beacon: dates, times, days of the week, and hours of the day
- **Injected beacons** that you or another program can add for a few minutes or hours
- **Pi health**, such as temperature and uptime, as telemetry graphs or in a beacon's text
- **Countdowns** to any event, such as a hamfest, a club meeting or a holiday, that read "in 12 days", "tomorrow" and "today"
- **A preview** of what goes out next and when
- **On and off switches** for each beacon, and a check for mistakes
- **A default beacon** for when nothing else is active

It needs Python 3.11 or later and nothing else, so it runs on Raspberry Pi OS 12 (Bookworm) or newer.

## Quick guide

You don't need to know git. Once you have a copy, four scripts do the common jobs. Run them from the `APRX-Beacon` folder.

| To do this | Run |
|---|---|
| Test your beacons and see what goes out next | `./test.sh` |
| Install the script for aprx | `./install.sh` |
| Change your beacons, then check them | `./edit.sh` |
| Get the newest version | `./update.sh` |

Don't put `sudo` in front of them. They ask for your password if they need it.

## Get it for the first time

You do this once. Connect to your Pi with SSH, then type each command and press Enter.

1. Install git, the program that downloads the copy:

   ```bash
   sudo apt update
   sudo apt install git
   ```

2. Go to your home folder:

   ```bash
   cd ~
   ```

3. Download ("clone") the project. This makes a folder called `APRX-Beacon`:

   ```bash
   git clone https://github.com/n8xja/APRX-Beacon.git
   ```

4. Go into that folder:

   ```bash
   cd APRX-Beacon
   ```

5. Test it. Nothing is transmitted, and nothing on your station changes:

   ```bash
   ./test.sh
   ```

The preview looks like this:

```
Now: Thu Dec 24 12:44
Last sent: nothing yet

Next 4 (the order is exact, the times are estimates):
   1  Thu Dec 24 12:44  christmas         Merry Christmas and Happy New Year - 73
   2  Thu Dec 24 12:53  aprsthursday      N8XJA - Happy APRSTHURSDAY
   3  Thu Dec 24 13:02  christmas         Merry Christmas and Happy New Year - 73
   4  Thu Dec 24 13:11  christmas         Merry Christmas and Happy New Year - 73

On the air today:
  christmas         weight 2; last day Fri Jan 1, 2027 (in 8 days)
  aprsthursday      weight 1; on Thu

Default:
  fill-in           sent only when nothing else is active

Turned off:
  hamfest
```

## Install

1. Go to the folder and install:

   ```bash
   cd ~/APRX-Beacon
   ./install.sh
   ```

   This puts the script in `/usr/local/bin` and creates your config file, `/etc/aprx-beacons.conf`, from the example. If you already have either one, your config file is kept, and the old script is saved as `/usr/local/bin/aprx_beacon.py.old`.

2. Put in your own position, symbol and beacons. If `aprx.conf` has a `myloc` line, your position already comes from there:

   ```bash
   ./edit.sh
   ```

   This opens the config file in your system's default editor. On a new Raspberry Pi that is usually nano: press Ctrl+O and Enter to save, then Ctrl+X to leave. The script then checks your changes and shows what goes out next.

   To use a different editor, such as vim, pick it from the list this shows:

   ```bash
   sudo update-alternatives --config editor
   ```

3. Tell aprx to use it. Open the aprx config file:

   ```bash
   sudo nano /etc/aprx.conf
   ```

   Leave one beacon line in the `<beacon>` section:

   ```
   <beacon>
       cycle-size  10m
       beacon via WIDE1-1,WIDE2-1 exec /usr/local/bin/aprx_beacon.py
   </beacon>
   ```

   Put a `#` in front of any other `beacon` lines, because they would air alongside the rotation. `./install.sh` lists them for you. The `via` path is always set here, not in the script. [Choosing a cycle-size](#choosing-a-cycle-size) explains the timing.

4. Restart aprx. From here on, your station transmits the new beacons:

   ```bash
   sudo systemctl restart aprx
   ```

   The first beacon goes out about 30 seconds later. After that, `./test.sh` shows when it was sent.

## Update to a newer version

Do this whenever you want the latest version, after the first download.

1. Connect to your Pi with SSH and go to the folder:

   ```bash
   cd ~/APRX-Beacon
   ```

2. Update:

   ```bash
   ./update.sh
   ```

   This downloads the newest version. If you have installed the script, it also replaces the installed one. Your beacons in `/etc/aprx-beacons.conf` are not touched, and aprx does not need a restart.

3. Test it:

   ```bash
   ./test.sh
   ```

If you edited files inside the `APRX-Beacon` folder, they stay as they are. The exception is a file that the update also changes: your copy is moved to a folder called `my-changes-` and the date.

If `./update.sh` says "No such file or directory", your copy is older than that script. Run `git pull` once, then `./update.sh`.

### Go back to the version before

```bash
sudo cp /usr/local/bin/aprx_beacon.py.old /usr/local/bin/aprx_beacon.py
```

## Commands

After you install, these work from any folder.

| Command | What it does |
|---|---|
| `aprx_beacon.py --next` | Shows the next 10 beacons, and which beacons are on the air, waiting, expired or off. Changes nothing. |
| `aprx_beacon.py --next 25` | Shows the next 25 |
| `aprx_beacon.py --check` | Lists mistakes with line numbers, and shows each packet as it would be sent |
| `sudo aprx_beacon.py --off christmas` | Turns a beacon off |
| `sudo aprx_beacon.py --on christmas` | Turns a beacon on |
| `aprx_beacon.py --inject LABEL ...` | Adds a beacon for a limited time. See [Injected beacons](#injected-beacons). |
| `aprx_beacon.py --injected` | Lists injected beacons |
| `aprx_beacon.py --cancel LABEL` | Removes an injected beacon |
| `aprx_beacon.py --show-config` | Prints a `<beacon>` block for `aprx.conf` |
| `aprx_beacon.py` | Prints the next beacon and moves the rotation on. This is what aprx runs. |

Add `--config FILE` to use a file other than `/etc/aprx-beacons.conf`.

Edits take effect at the next beacon. aprx does not need a restart.

## Choosing a cycle-size

`cycle-size` in `/etc/aprx.conf` sets how often a beacon goes out. The script reads it from there, so you set it in one place. After you change it, restart aprx.

**Use the exec line as your only beacon line.** Then everything on the air comes from this rotation, and the timing is simple: one beacon per cycle. If you keep other `beacon` lines, aprx sends each of them once per cycle too, spread between the rotation's beacons.

**Expect slightly shorter gaps than you set.** aprx varies them on purpose, so stations don't keep transmitting at the same moment. A cycle takes 80 to 100 percent of `cycle-size`.

**The beacons share the cycle.** With five beacons of equal weight, each one airs every fifth time:

| `cycle-size` | A beacon goes out every | Each of five beacons airs about every |
|---|---|---|
| `5m` | 4 to 5 minutes | 20 to 25 minutes |
| `10m` | 8 to 10 minutes | 40 to 50 minutes |
| `20m` | 16 to 20 minutes | 80 to 100 minutes |

**Think of the channel.** Everyone nearby shares one frequency, and a path such as `WIDE1-1,WIDE2-1` makes other digipeaters repeat each beacon. For a fixed station, 10 minutes or more is a good place to start. A shorter cycle makes more sense on a quiet channel, with a shorter path, or for a while during an event.

## The config file

[`aprx-beacons.conf`](aprx-beacons.conf) is a working example. It has a `[settings]` section and one section for each beacon.

```ini
[settings]
lat      = 3821.90N
lon      = 08145.30W
symbol   = I#

[hamfest]
active = yes
type   = position
text   = Our hamfest is {countdown}
weight = 2
start  = 2027-05-01
event  = 2027-06-12
```

### Settings

| Line | Meaning |
|---|---|
| `lat`, `lon` | Your position in degrees and minutes: `DDMM.mmN` and `DDDMM.mmW`, not decimal degrees. Leave both out to use `myloc` from `aprx.conf`. |
| `symbol` | Two characters: `/`, `\` or an overlay (0-9, A-Z), then the [symbol](http://www.aprs.org/symbols.html) |
| `save_file` | Where the counter and the place in the rotation are saved. See [Saved counter and rotation](#saved-counter-and-rotation). |
| `inject_folder` | Where injected beacons are kept. Normally `/var/lib/aprx-beacon/injected`. |
| `aprx_conf` | Where your aprx config file is, if not `/etc/aprx.conf`. It is only read, never changed. |
| `interval` | The time between beacons, used only if `cycle-size` can't be read from `aprx.conf` |
| `callsign` | Your callsign, only needed if it can't be read from `aprx.conf` |

### What comes from aprx.conf

The script reads these from `aprx.conf` each time it runs, so you don't have to enter them twice. It never changes that file.

| Value | Taken from | If you also set it in `[settings]` |
|---|---|---|
| Time between beacons | `cycle-size` in the `<beacon>` section with the exec line | `aprx.conf` is used |
| Callsign | `srccall` on the exec line, or else the interface's `callsign`, or else `mycall` | `[settings]` is used |
| Position | `myloc`, such as `myloc lat 3821.90N lon 08145.30W` | `[settings]` is used |

`--check` lists each value and where it came from, and warns if the two files disagree. The path (`via`) is shown too, but aprx adds it, not this script.

The symbol has to be in `[settings]`, because `aprx.conf` only has symbols on its own beacon lines.

### Beacons

| Line | Meaning | If left out |
|---|---|---|
| `active` | `yes` or `no` | `yes` |
| `type` | `position`, `status`, `bulletin`, `object` or `telemetry` | `position` |
| `text` | What to say | |
| `weight` | From 1 to 100. A weight of 2 airs twice as often as 1. | `1` |
| `start`, `stop` | First and last day, both included. Can have a time. | no limit |
| `days` | Days of the week, such as `Thu` or `Sat, Sun` | every day |
| `hours` | Time of day, such as `17:00-20:00` | all day |
| `event` | The day `{countdown}` counts to, or `2027-05-21 to 2027-05-23` | |
| `default` | `yes` on one beacon, sent only when nothing else is active | `no` |
| `name` | For an object, its name (up to 9 characters). For a bulletin, `BLN1`, `BLN2` and so on. | `BLN1` for a bulletin |
| `values` | For telemetry, up to five readings. See [Pi health](#pi-health). | all five |
| `lat`, `lon`, `symbol` | For an object, or a position that differs from `[settings]` | from `[settings]` |

A line that starts with `#` is a comment.

### Dates and times

- `2027-05-21` happens once. `05-21` happens every year.
- A yearly range can cross New Year, such as `start = 12-20` with `stop = 01-01`. It needs both dates.
- Add a 24 hour time to be exact: `stop = 2026-12-26 14:30` ends at 2:30 PM. Without a time, the whole day counts.
- `hours = 17:00-20:00` limits a beacon to that part of each day. `22:00-02:00` runs past midnight, and belongs to the day it began.
- Days start at midnight in the Pi's own time zone. Check it with `timedatectl`.
- A beacon with a one-time `event` and no `stop` ends after the event.

```ini
# Tuesdays from 5 to 8 PM
[net-reminder]
text  = Net tonight at 8 PM
days  = Tue
hours = 17:00-20:00

# One afternoon
[road-work]
text  = Expect delays on Route 60
start = 2027-04-10 09:00
stop  = 2027-04-10 14:30
```

### Count down to any event

Put `{countdown}` in the text and the date in `event`. You can have as many countdowns as you like, each with its own event.

```ini
# One day. Starts airing June 1 and ends after the event.
[club-picnic]
text  = Club picnic {countdown}
start = 2027-06-01
event = 2027-07-10

# Several days. Reads "today" on each of them.
[special-event]
text  = Special event station {countdown}
event = 2027-09-10 to 2027-09-12

# Every year. Leave out the year.
[new-year]
text  = New Year {countdown}
start = 12-26
stop  = 01-01
event = 01-01
```

### Text

| Placeholder | Becomes |
|---|---|
| `{countdown}` | `in 12 days`, `tomorrow`, `today` (on every day of the event), `yesterday`, `2 days ago` |
| `{count}` | The number of beacons sent, such as `000042` |
| `{utc}` | The UTC date and time, such as `2026-12-24 17:44z` |
| `{cpu_temp}`, `{cpu_load}`, `{memory}`, `{disk}`, `{uptime}` | Readings from the Pi, such as `52C`, `7%`, `35%`, `41%`, `12d 3h`. Becomes `n/a` if the Pi can't provide one. |

APRS allows 43 characters for a position or object, 62 for a status and 67 for a bulletin. `--check` warns about longer text, which is still sent but may be cut off on some radios.

## Injected beacons

An injected beacon is one you add with a command, for a limited time, without editing the config file. Another program, such as a weather script, can run the same command.

```bash
aprx_beacon.py --inject weather --type bulletin --name BLN1 --for 1h --weight 10 --text "Severe storm warning until 3 PM"
```

| Part | Meaning |
|---|---|
| `--inject weather` | A label you make up. It never goes on the air. Use a different one for each beacon you want at the same time. |
| `--for 1h` | How long to keep sending it, such as `20m`, `1h30m` or `2d`. This is required. |
| `--text "..."` | What to say, in quotes. Required. Can include the same placeholders as the config file, except `{countdown}`. |
| `--type` | `bulletin` (if left out), `status`, `position` or `object` |
| `--name` | For a bulletin, `BLN1` (if left out), `BLN2` and so on. For an object, its name. |
| `--weight` | From 1 to 100, and 1 if left out. A high weight takes most of the air time. |
| `--lat`, `--lon`, `--symbol` | For an object or position that isn't at your station |

It goes out on the next turn, then shares the air by weight. If several are waiting, they go out in the order they arrived. Allow more than one cycle in `--for`, or it may end before its turn.

- **See them:** `aprx_beacon.py --injected`
- **End one early:** `aprx_beacon.py --cancel weather`
- **Change one:** inject the same label again. New text goes out on the next turn. The same text only gets the new end time.

Give each active bulletin its own `--name`. Radios treat a new `BLN1` as replacing the old one.

Injected beacons survive a restart of aprx or the Pi. Any account on the Pi can add them without `sudo`, but can only change or cancel its own. **Everything injected goes out under your callsign**, so only give accounts on the Pi to people you trust with that.

If you see "you can't write in", run `sudo aprx_beacon.py --setup` once. `./install.sh` normally does this.

## Pi health

A telemetry beacon sends readings that sites such as [aprs.fi](https://aprs.fi) can show as graphs:

```ini
[pi-health]
type   = telemetry
values = cpu_temp, cpu_load, memory, disk, uptime
```

| Reading | Meaning |
|---|---|
| `cpu_temp` | Processor temperature in Celsius |
| `cpu_load` | Average load over 5 minutes, as a percentage of all processor cores. Over 100% means work is waiting. |
| `memory` | Memory in use, as a percentage |
| `disk` | SD card or disk in use, as a percentage |
| `uptime` | Whole days since the Pi started |

It also sends a **low power warning** (`LoPwr`), which is on if the supply voltage has been too low at any time since the Pi started. A weak power supply is a common cause of trouble.

A reading the Pi can't provide is left out. The names and units take four packets, sent before the first numbers and again every 8 hours. Each takes a turn in the rotation, so with several beacons the first numbers can take an hour or two.

Telemetry has to carry the same callsign as your beacons. The script finds it in `aprx.conf`, and `--check` shows which one it uses.

**aprx sends telemetry of its own**, about radio traffic, under the callsign of each radio interface. A site such as aprs.fi can't tell the two apart, and would mix them in one set of graphs. `--check` warns about this. Choose one:

- **Pi health graphs:** in `/etc/aprx.conf`, put `telem-to-is false` in the `<interface>` section, then restart aprx. This ends aprx's radio traffic graphs.
- **Radio traffic graphs:** leave `aprx.conf` alone, and put the Pi's readings in a beacon's text, as shown next, instead of using a telemetry beacon.

You can put readings in any beacon's text:

```ini
[pi-status]
type = status
text = Up {uptime}, CPU {cpu_temp}
```

This example is a status, which counts as an active beacon, so the default beacon waits. Keep a position beacon in the rotation as well.

## How the rotation works

Beacons take turns in proportion to their weights, spread out rather than back to back. The order is fixed, not random, so `--next` can show it exactly. When beacons come, go or change weight, the rest keep their place.

The default beacon goes out only when no other beacon in the config file is active. Telemetry and injected beacons don't count as active for this, so your station's position stays on the air alongside them.

The preview's times are estimates. aprx waits between 80 and 100 percent of `cycle-size`, so a 10 minute cycle sends a beacon every 8 to 10 minutes. If midnight falls between the estimated and actual time, a beacon that starts or stops that day can shift the order.

A status, bulletin, object or telemetry beacon does not carry your station's position. `--check` warns if there are times when no position beacon is active.

## Saved counter and rotation

The counter and the place in the rotation are kept in one small file, `/var/lib/aprx-beacon/state.json`. The script creates it, and its folder, when needed. To keep it somewhere else, set a full path in `[settings]`:

```ini
save_file = /home/pi/aprx-beacon/state.json
```

A folder works too, and gets a `state.json` in it. A new location starts a new count unless you copy the old file there. Without a saved file, the count carries on from the `.beacon_counter` of the first version of this script, if that is next to the script.

Beacons keep going out if the file can't be used:

| Problem | What happens |
|---|---|
| The file or folder is missing | It is created |
| The file is damaged | It is replaced, and the count starts over |
| The location can't be written | The beacon is still sent. The clock decides whose turn it is, so beacons still rotate, but `{count}` stops going up and `--next` can't predict the order. |

To set the counter back to zero, delete the file.

## Troubleshooting

A mistake in one beacon skips only that beacon. `--check` shows what is wrong. Problems found while aprx is running the script go to the system log:

```bash
journalctl -t aprx_beacon
```

To see what aprx itself sent, look in `/var/log/aprx/aprx-rf.log`.

## Moving from the first version

- `HAMVENTION_DATE` and the other settings inside the script are now in `/etc/aprx-beacons.conf`.
- The countdown changes at local midnight. It used to change at midnight UTC.
- The symbol is checked. The first version sent `##`, which is not a valid APRS symbol.
- `--show-config` used to put `srccall` and `timeout` on their own lines. aprx refuses to start with those, so remove them if you copied that block.

## Files

| File | Purpose |
|---|---|
| `aprx_beacon.py` | The script |
| `aprx-beacons.conf` | Example config file |
| `test.sh`, `install.sh`, `edit.sh`, `update.sh` | Scripts for the common jobs |
| `tests/` | Tests for developers: `python3 -m unittest discover tests` |

## License

[MIT](LICENSE)

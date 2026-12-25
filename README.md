# APRX-Beacon

Rotating APRS beacons for the [aprx](https://github.com/PhirePhly/aprx) iGate and digipeater, made for a Raspberry Pi. aprx runs the script each time a beacon is due, and the script sends the next beacon from one config file.

- **Weighted rotation** of position, status, bulletin and object beacons
- **Dates** for each beacon: one time, every year, or days of the week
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

2. Put in your own position, symbol and beacons:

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

   Put a `#` in front of any other `beacon` lines, because they would air alongside the rotation. `./install.sh` lists them for you. The `via` path is always set here, not in the script.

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
| `aprx_beacon.py --show-config` | Prints a `<beacon>` block for `aprx.conf` |
| `aprx_beacon.py` | Prints the next beacon and moves the rotation on. This is what aprx runs. |

Add `--config FILE` to use a file other than `/etc/aprx-beacons.conf`.

Edits take effect at the next beacon. aprx does not need a restart.

## The config file

[`aprx-beacons.conf`](aprx-beacons.conf) is a working example. It has a `[settings]` section and one section for each beacon.

```ini
[settings]
interval = 10m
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
| `interval` | The same time as `cycle-size` in `aprx.conf`. Used only to estimate times. |
| `lat`, `lon` | Your position in degrees and minutes: `DDMM.mmN` and `DDDMM.mmW`, not decimal degrees |
| `symbol` | Two characters: `/`, `\` or an overlay (0-9, A-Z), then the [symbol](http://www.aprs.org/symbols.html) |
| `save_file` | Where the counter and the place in the rotation are saved. See [Saved counter and rotation](#saved-counter-and-rotation). |

### Beacons

| Line | Meaning | If left out |
|---|---|---|
| `active` | `yes` or `no` | `yes` |
| `type` | `position`, `status`, `bulletin` or `object` | `position` |
| `text` | What to say | |
| `weight` | From 1 to 100. A weight of 2 airs twice as often as 1. | `1` |
| `start`, `stop` | First and last day, both included | no limit |
| `days` | Days of the week, such as `Thu` or `Sat, Sun` | every day |
| `event` | The day `{countdown}` counts to, or `2027-05-21 to 2027-05-23` | |
| `default` | `yes` on one beacon, sent only when nothing else is active | `no` |
| `name` | For an object, its name (up to 9 characters). For a bulletin, `BLN1`, `BLN2` and so on. | `BLN1` for a bulletin |
| `lat`, `lon`, `symbol` | For an object, or a position that differs from `[settings]` | from `[settings]` |

A line that starts with `#` is a comment.

### Dates

- `2027-05-21` happens once. `05-21` happens every year.
- A yearly range can cross New Year, such as `start = 12-20` with `stop = 01-01`. It needs both dates.
- Days start at midnight in the Pi's own time zone. Check it with `timedatectl`.
- A beacon with a one-time `event` and no `stop` ends after the event.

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

APRS allows 43 characters for a position or object, 62 for a status and 67 for a bulletin. `--check` warns about longer text, which is still sent but may be cut off on some radios.

## How the rotation works

Beacons take turns in proportion to their weights, spread out rather than back to back. The order is fixed, not random, so `--next` can show it exactly. The rotation starts over when the set of active beacons or their weights change.

The preview's times are estimates. aprx waits between 80 and 100 percent of `cycle-size`, so a 10 minute cycle sends a beacon every 8 to 10 minutes. If midnight falls between the estimated and actual time, a beacon that starts or stops that day can shift the order.

A status, bulletin or object does not carry your station's position. `--check` warns if there are days when no position beacon is active.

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

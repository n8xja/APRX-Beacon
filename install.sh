#!/bin/bash
# Install the beacon script, or replace it with the version in this folder.
# Your config file and aprx.conf are never changed.
#
#   ./install.sh

cd "$(dirname "$0")" || exit 1
program=${BEACON_PROGRAM:-/usr/local/bin/aprx_beacon.py}
config=${BEACON_CONFIG:-/etc/aprx-beacons.conf}
aprx_conf=${APRX_CONFIG:-/etc/aprx.conf}

fail() {
    echo "$1" >&2
    echo "Nothing was installed." >&2
    exit 1
}

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    fail "This needs Python 3.11 or later, which comes with Raspberry Pi OS 12 (Bookworm)."
fi
python3 aprx_beacon.py --config aprx-beacons.conf --check >/dev/null ||
    fail "The beacon script in this folder doesn't work with its own example."

sudo=""
if [ ! -w "$(dirname "$program")" ] || [ ! -w "$(dirname "$config")" ]; then
    sudo=sudo
    echo "Installing needs administrator rights, so you may be asked for your password."
fi

if [ -e "$program" ] && ! cmp -s aprx_beacon.py "$program"; then
    $sudo cp -p "$program" "$program.old" || fail "Could not keep a copy of the old version."
    echo "Kept the old version as $program.old"
fi
$sudo install -m 755 aprx_beacon.py "$program" || fail "Could not write $program."
echo "Installed $program"

if [ -e "$config" ]; then
    echo "Kept your config file, $config"
else
    $sudo install -m 644 aprx-beacons.conf "$config" || exit 1
    echo "Created $config from the example."
    myloc='^[[:space:]]*myloc[[:space:]]+lat[[:space:]]+[0-9]{4}[.][0-9]{2}[NS][[:space:]]+lon'
    if grep -qiE "$myloc" "$aprx_conf" 2>/dev/null; then
        $sudo sed -i '/^\[settings\]/,/^\[fill-in\]/ s/^\(lat\|lon\) /#&/' "$config"
        echo "Your position comes from the myloc line in $aprx_conf."
        echo "Next: run ./edit.sh to put in your own symbol and beacons."
    else
        echo "Next: run ./edit.sh to put in your own position, symbol and beacons."
    fi
fi

# Other programs and accounts put injected beacons here.
$sudo python3 "$program" --config "$config" --setup ||
    echo "Injecting beacons won't work yet, but everything else will."

# Look at aprx.conf and say what is left to do there.
if [ -e "$aprx_conf" ]; then
    reader=""
    [ -r "$aprx_conf" ] || reader=sudo
    beacons=$($reader grep -niE '^[[:space:]]*beacon[[:space:]]' "$aprx_conf")
    others=$(grep -vF "exec $program" <<<"$beacons")
    if ! grep -qF "exec $program" <<<"$beacons"; then
        echo
        echo "To start using it, put this line in the <beacon> section of $aprx_conf:"
        echo "    beacon via WIDE1-1,WIDE2-1 exec $program"
    fi
    if [ -n "$others" ]; then
        echo
        echo "These lines in $aprx_conf also send beacons, alongside the rotation."
        echo "Put a # in front of any you don't want:"
        sed 's/^\([0-9]*\):[[:space:]]*/    line \1: /' <<<"$others"
    fi
    echo
    echo "If you change $aprx_conf, restart aprx: sudo systemctl restart aprx"
fi

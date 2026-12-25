#!/bin/bash
# Edit your beacons, then check them for mistakes.
#
#   ./edit.sh
#
# This opens the system's default editor. To choose another one:
#   sudo update-alternatives --config editor

cd "$(dirname "$0")" || exit 1
config=${BEACON_CONFIG:-/etc/aprx-beacons.conf}

if [ ! -e "$config" ]; then
    echo "There is no $config yet. Run ./install.sh first." >&2
    exit 1
fi
editor=${BEACON_EDITOR:-/usr/bin/editor}      # the link update-alternatives sets
[ -x "$editor" ] || editor=nano
if [ -w "$config" ]; then
    "$editor" "$config"
else
    sudo "$editor" "$config"
fi
./test.sh "$config"

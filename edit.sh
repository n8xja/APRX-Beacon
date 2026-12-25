#!/bin/bash
# Edit your beacons, then check them for mistakes.
#
#   ./edit.sh

cd "$(dirname "$0")" || exit 1
config=${BEACON_CONFIG:-/etc/aprx-beacons.conf}

if [ ! -e "$config" ]; then
    echo "There is no $config yet. Run ./install.sh first." >&2
    exit 1
fi
if [ -w "$config" ]; then
    ${EDITOR:-nano} "$config"
else
    sudo "${EDITOR:-nano}" "$config"
fi
./test.sh "$config"

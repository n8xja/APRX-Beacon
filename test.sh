#!/bin/bash
# Check your beacons and preview what goes out next. Nothing is transmitted
# and nothing is changed.
#
#   ./test.sh          your installed config file, or the example if none
#   ./test.sh FILE     another config file

config=${BEACON_CONFIG:-/etc/aprx-beacons.conf}
[ $# -eq 0 ] || config=$(realpath "$1")     # before the folder changes
cd "$(dirname "$0")" || exit 1

if [ $# -eq 0 ] && [ ! -e "$config" ]; then
    config=aprx-beacons.conf
    echo "You have no installed config file yet, so this tests the example."
fi

echo "Testing $config. Nothing is transmitted."
echo
echo "=== Check for mistakes ==="
python3 aprx_beacon.py --config "$config" --check
result=$?
echo
echo "=== What goes out next ==="
python3 aprx_beacon.py --config "$config" --next || result=1
echo
if [ "$result" -eq 0 ]; then
    echo "Test finished: no mistakes found."
else
    echo "Test finished: something needs fixing. See the messages above."
fi
exit "$result"

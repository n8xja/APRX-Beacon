#!/bin/bash
# Get the newest version, and install it if you have installed it before.
# Your config file in /etc is never changed.
#
#   ./update.sh              update the version you have
#   ./update.sh --release    leave a test version and go to the released one

# Everything is in a function, so bash has read the whole file before the
# update replaces it.
main() {
    cd "$(dirname "$0")" || exit 1
    program=${BEACON_PROGRAM:-/usr/local/bin/aprx_beacon.py}

    command -v git >/dev/null || fail "This needs git. Install it with: sudo apt install git"
    [ -e .git ] || fail "This folder was not made with git clone, so it can't be updated.
See 'Get it for the first time' in the README."
    [ -O .git ] || fail "This folder belongs to another user. If you used sudo, run it again without sudo."

    echo "Looking for a new version..."
    git fetch --quiet --prune origin ||
        fail "Could not reach GitHub. Check the internet connection and try again."

    branch=$(git symbolic-ref --quiet --short HEAD)
    if [ "$1" = "--release" ]; then
        target=main
    elif [ -n "$branch" ] && git rev-parse --quiet --verify "origin/$branch" >/dev/null; then
        target=$branch
    else
        echo "The version you have was a test version that is finished, so this moves to the released one."
        target=main
    fi

    git cat-file -e "origin/$target:update.sh" 2>/dev/null ||
        fail "The released version doesn't include this script yet, so nothing was changed."

    if [ "$branch" = "$target" ] && git merge-base --is-ancestor "origin/$target" HEAD; then
        echo "You already have the newest version."
    else
        keep_changes "origin/$target"
        if [ "$branch" != "$target" ]; then
            git checkout --quiet "$target" || fail "Could not switch to the released version."
        fi
        git merge --quiet --ff-only "origin/$target" >/dev/null ||
            fail "This copy has its own saved changes, so it can't be updated automatically.
The simplest fix is to rename this folder and clone a new copy, as the README shows."
        echo "Updated. The latest change is: $(git log -1 --format='%s (%ad)' --date=short)"
    fi
    [ "$target" = main ] || ! git cat-file -e origin/main:update.sh 2>/dev/null ||
        echo "You are on a test version, $target. To go to the released version: ./update.sh --release"

    if [ ! -e "$program" ]; then
        echo "It is not installed yet. Try it with ./test.sh, then run ./install.sh"
    elif cmp -s aprx_beacon.py "$program"; then
        echo "The installed version is up to date."
    else
        echo
        ./install.sh
    fi
}

fail() {
    echo "$1" >&2
    exit 1
}

# Edited files stay as they are, unless the update to $1 changes them too. Those
# would block it, so set the user's copy aside first.
keep_changes() {
    local files folder
    files=$(comm -12 <(git diff --name-only HEAD | sort) <(git diff --name-only HEAD "$1" | sort))
    if [ -n "$files" ]; then
        folder=my-changes-$(date +%Y%m%d-%H%M%S)
        while IFS= read -r file; do
            [ -e "$file" ] || continue
            mkdir -p "$folder/$(dirname "$file")" && cp -p "$file" "$folder/$file" ||
                fail "Could not keep a copy of $file, so nothing was updated."
        done <<<"$files"
        echo "You had edited these files here. Your copies are in $folder:"
        sed 's/^/    /' <<<"$files"
        xargs -d '\n' git checkout --quiet HEAD -- <<<"$files" ||
            fail "Could not prepare this folder for the update."
    fi
}

main "$@"
exit

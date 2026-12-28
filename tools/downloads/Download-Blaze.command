#!/bin/bash
# Standalone downloader for Blaze on Apple Silicon. Requires only macOS tools.
# No installation, app launch, elevated privileges or GitHub login.
set -eu
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
export LC_ALL=C
version=0.19.14
url='https://github.com/Brooth-C/blaze/releases/download/macos-v0.19.14/Blaze-Mac-arm64.zip'
bytes=1205302455
digest='23708fb866df53df0206852d775a7ec160f5f27f6fc0602e79176d68bf9b5989'
chunk=$((32*1024*1024))
count=$(((bytes+chunk-1)/chunk))
connections=6
dest="$HOME/Downloads"
zip="$dest/Blaze-Mac-$version-arm64.zip"
cache="$HOME/Library/Caches/com.broothc.blaze.download-$version"

fail() { printf '\n%s\n' "$*" >&2; exit 1; }
size() { wc -c < "$1" | tr -d ' '; }
matches() { [ "$(shasum -a 256 < "$1" | cut -d' ' -f1)" = "$digest" ]; }
show() { printf '\nVerified download saved to %s\n' "$zip"; }
mkdir -p "$dest"
if [ -e "$zip" ] || [ -L "$zip" ]; then
    if [ -f "$zip" ] && [ ! -L "$zip" ] && matches "$zip"; then show; exit 0; fi
    fail "Move or rename the existing $zip first. It was left untouched."
fi
[ ! -L "$cache" ] || fail "The download cache must not be a symbolic link."
mkdir -p "$cache"
[ -O "$cache" ] || fail "The download cache has a different owner."
cd "$cache"
if ! mkdir lock 2>/dev/null; then
    if [ -f lock/pid ] && ! kill -0 "$(cat lock/pid)" 2>/dev/null; then
        rm -- lock/pid && rmdir lock && mkdir lock || fail "Could not reopen the cache."
    else
        fail "Another Blaze download is in progress."
    fi
fi
echo "$$" > lock/pid
assembly=''
workers=''
cleanup() {
    trap - EXIT INT TERM HUP
    for worker in $workers; do kill "$worker" 2>/dev/null || true; done
    wait || true
    for stale in ./chunk.*; do
        if [ -f "$stale" ]; then rm -- "$stale"; fi
    done
    if [ -n "$assembly" ] && [ -f "$assembly" ]; then rm -- "$assembly"; fi
    rm -- lock/pid
    rmdir lock
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
fetch() {
    local index=$1 first last length part attempt status range tmp
    first=$((index*chunk))
    last=$((first+chunk-1))
    if [ "$last" -ge "$bytes" ]; then last=$((bytes-1)); fi
    length=$((last-first+1))
    part=$(printf '%04d.part' "$index")
    if [ -f "$part" ] && [ ! -L "$part" ] && [ "$(size "$part")" = "$length" ]; then
        printf 'Reusing part %d of %d\n' "$((index+1))" "$count"
        return 0
    fi
    tmp=$(mktemp ./chunk.XXXXXXXX)
    for attempt in 1 2 3 4; do
        # Resolve through the release URL each time so expired CDN links can refresh.
        if status=$(curl -q -fsSL --proto '=https' --proto-redir '=https' \
                --connect-timeout 15 --speed-limit 1024 --speed-time 45 --max-time 600 \
                --range "$first-$last" --max-filesize "$length" -D "$tmp.headers" \
                -o "$tmp" -w '%{http_code}' "$url"); then
            range=$(tr -d '\r' < "$tmp.headers" | awk 'tolower($1)=="content-range:" {v=$2" "$3} END {print v}')
            if [ "$status" = 206 ] && [ "$range" = "bytes $first-$last/$bytes" ] && [ "$(size "$tmp")" = "$length" ]; then
                mv "$tmp" "$part"
                rm -- "$tmp.headers"
                printf 'Downloaded part %d of %d\n' "$((index+1))" "$count"
                return 0
            fi
        fi
        if [ "$attempt" -lt 4 ]; then sleep "$((attempt*2))"; fi
    done
    rm -- "$tmp"
    if [ -f "$tmp.headers" ]; then rm -- "$tmp.headers"; fi
    return 1
}
lane() {
    local i=$1
    while [ "$i" -lt "$count" ]; do
        fetch "$i" || exit 1
        i=$((i+connections))
    done
}
printf 'Blaze %s for Apple Silicon - %d connections - %d parts\n' "$version" "$connections" "$count"
printf 'Close this window to pause. Run this file again to reuse finished parts.\n'
for ((i=0; i<connections; i++)); do
    lane "$i" &
    workers="$workers $!"
done
failed=0
for worker in $workers; do wait "$worker" || failed=1; done
workers=''
[ "$failed" = 0 ] || fail "Connection failed. Run the downloader again to resume, or use the normal GitHub ZIP."
printf 'Joining the files and checking SHA-256...\n'
assembly=$(mktemp "$dest/.Blaze-assembly.XXXXXXXX")
for ((i=0; i<count; i++)); do cat "$(printf '%04d.part' "$i")" >> "$assembly"; done
if ! matches "$assembly"; then
    for ((i=0; i<count; i++)); do rm -- "$(printf '%04d.part' "$i")"; done
    fail "The checksum did not match. No ZIP was published. Run again to download a fresh copy."
fi
# Link only when the destination is absent, without overwriting another download.
ln "$assembly" "$zip" || fail "Could not create $zip. Check the Downloads folder."
for ((i=0; i<count; i++)); do rm -- "$(printf '%04d.part' "$i")"; done
show

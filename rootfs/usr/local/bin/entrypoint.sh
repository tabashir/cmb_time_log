#!/bin/sh
# Make sure the data dir exists and is owned by PUID:PGID, then drop root and run the app.
set -e
DATA_DIR="${DATA_DIR:-/db}"
mkdir -p "$DATA_DIR"

if [ "$(id -u)" = "0" ]; then
    PUID="${PUID:-1000}"
    PGID="${PGID:-1000}"
    if [ "$PUID" = "0" ]; then
        echo "entrypoint: refusing to run as root (PUID=0)" >&2
        exit 1
    fi
    # Only touch files that need it (normally just a freshly created dir).
    find "$DATA_DIR" \( ! -uid "$PUID" -o ! -gid "$PGID" \) -exec chown "$PUID:$PGID" {} +
    exec env HOME=/tmp setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
fi

# Already started as non-root (e.g. docker run --user): just run.
exec "$@"

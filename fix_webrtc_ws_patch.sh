#!/usr/bin/env bash
# fix_webrtc_ws_patch.sh
#
# Context
# -------
# The Omniverse digital-twins stack (NVIDIA blueprint) ships a web-app container
# (`rtdt-web-app` / `digital_twins-web-1`) whose built `index.html` in this
# deployment was manually modified to monkey-patch window.WebSocket, rewriting
# any `ws://<host>:49100/...` signaling URL to `ws://<host>:443/...`.
#
# That rewrite is needed when browsers reach the app through the host nginx
# reverse-proxy on :443 (TLS) — nginx terminates TLS and forwards /sign_in
# upstream to Kit's signaling server at :49100.
#
# But the rewrite was unconditional AND used `ws://` (not `wss://`) against a
# TLS-only port, which:
#   - breaks local access via `http://localhost/` or VNC-rendered Chrome on
#     the instance (the only route a host browser can actually use, because
#     :49100 is only reachable over loopback);
#   - also breaks external access (plain ws:// to a TLS port silently fails).
#
# After a container restart the patch got re-applied by whoever originally
# hand-edited the file, so the UI loads but the 3D viewport stays blank —
# matching the symptom "UI shows but no 3D streaming on VNC".
#
# Fix
# ---
# Replace the unconditional patch with a conditional one that:
#   1. Bypasses the rewrite entirely when the browser is on localhost /
#      127.0.0.1 (direct access to Kit :49100 works).
#   2. For any other origin, upgrades `ws://...:49100` to `wss://...:443`
#      so it actually matches the TLS port.
#
# Usage
# -----
#   ./fix_webrtc_ws_patch.sh                  # patches digital_twins-web-1
#   WEB_CONTAINER=my-web-1 ./fix_webrtc_ws_patch.sh
#
# Idempotent: re-running replaces the existing patch with the fixed version.

set -euo pipefail

CONTAINER="${WEB_CONTAINER:-digital_twins-web-1}"
INDEX_PATH="/usr/share/nginx/html/index.html"

if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
    echo "ERROR: container '$CONTAINER' not found" >&2
    exit 1
fi

# Read current index.html from the container
current=$(docker exec "$CONTAINER" cat "$INDEX_PATH")

# Strip any existing <script>...window.WebSocket...</script> block.
stripped=$(printf '%s' "$current" | awk '
    /<script>[[:space:]]*$/ { buf=$0"\n"; inblock=1; next }
    inblock {
        buf=buf $0 "\n"
        if ($0 ~ /<\/script>/) {
            if (buf ~ /window\.WebSocket/) { buf=""; inblock=0; next }
            printf "%s", buf; buf=""; inblock=0
        }
        next
    }
    { print }
')

# Read-modify-write: inject the corrected patch just before the closing </head>.
patched=$(printf '%s' "$stripped" | awk '
    /<\/head>/ && !done {
        print "    <script>"
        print "      (function () {"
        print "        var h = location.hostname;"
        print "        if (h === \"localhost\" || h === \"127.0.0.1\" || h === \"::1\") return;"
        print "        var OrigWS = window.WebSocket;"
        print "        function PatchedWS(url) {"
        print "          var newUrl = url.replace(/^ws:\\/\\/([^/:]+):49100/, \"wss://$1:443\");"
        print "          if (newUrl !== url) console.log(\"[WS PATCH]\", url, \"->\", newUrl);"
        print "          var args = Array.prototype.slice.call(arguments, 1);"
        print "          return new (Function.prototype.bind.apply(OrigWS, [null, newUrl].concat(args)))();"
        print "        }"
        print "        PatchedWS.prototype = OrigWS.prototype;"
        print "        [\"CONNECTING\",\"OPEN\",\"CLOSING\",\"CLOSED\"].forEach(function (k) { PatchedWS[k] = OrigWS[k]; });"
        print "        window.WebSocket = PatchedWS;"
        print "      })();"
        print "    </script>"
        done=1
    }
    { print }
')

# Write back into the container
tmp=$(mktemp)
printf '%s' "$patched" > "$tmp"
docker cp "$tmp" "$CONTAINER:$INDEX_PATH"
rm -f "$tmp"
# docker cp preserves the temp file's 0600 perms; nginx runs as non-root so
# re-grant world-read on the patched file.
docker exec "$CONTAINER" chmod 644 "$INDEX_PATH"

echo "Patched $INDEX_PATH in $CONTAINER."
echo "Verify with: docker exec $CONTAINER head -30 $INDEX_PATH"

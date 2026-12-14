#!/bin/sh
# Rebuilds dashboard/static/css/app.css. Needed only after changing dashboard classes.
# Uses an existing local Tailwind 3 install; override with TAILWIND=/path/to/tailwindcss/lib/cli.js
set -e
cd "$(dirname "$0")/.."
TAILWIND=${TAILWIND:-/var/www/op3n-view/node_modules/tailwindcss/lib/cli.js}
node "$TAILWIND" -c dashboard/tailwind.config.js -i dashboard/src/app.css -o dashboard/static/css/app.css --minify

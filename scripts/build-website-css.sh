#!/bin/sh
# Rebuilds website/static/css/site.css. Needed only after changing website classes.
# Uses an existing local Tailwind 3 install; override with TAILWIND=/path/to/tailwindcss/lib/cli.js
set -e
cd "$(dirname "$0")/.."
TAILWIND=${TAILWIND:-/var/www/op3n-view/node_modules/tailwindcss/lib/cli.js}
node "$TAILWIND" -c website/tailwind.config.js -i website/styles.css -o website/static/css/site.css --minify

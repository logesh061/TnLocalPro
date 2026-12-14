#!/bin/sh
# Rebuilds admin/static/admin.css. Needed only after changing admin classes.
set -e
cd "$(dirname "$0")/.."
TAILWIND=${TAILWIND:-/var/www/op3n-view/node_modules/tailwindcss/lib/cli.js}
node "$TAILWIND" -c admin/tailwind.config.js -i admin/styles.css -o admin/static/admin.css --minify

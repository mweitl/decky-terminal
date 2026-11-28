#!/bin/bash
# Build an installable Decky ZIP without Docker or the Decky CLI.
# Python-only backend, so the plugin files are copied as they are.
set -euo pipefail
cd "$(dirname "$0")/.."

NAME="decky-terminal-mweitl"
OUT="out"
STAGE="$OUT/$NAME"

pnpm build
rm -rf "$OUT"
mkdir -p "$STAGE/dist"
cp dist/index.js "$STAGE/dist/"
cp main.py plugin.json package.json LICENSE README.md "$STAGE/"
rsync -a --exclude '__pycache__' py_modules "$STAGE/"
(cd "$OUT" && python3 -I -c "
import os, zipfile
with zipfile.ZipFile('$NAME.zip', 'w', zipfile.ZIP_DEFLATED) as z:
    for root, dirs, files in os.walk('$NAME'):
        dirs.sort()
        for f in sorted(files):
            z.write(os.path.join(root, f))
")
echo "built $OUT/$NAME.zip"

#!/usr/bin/env bash
# Explicit live check. Creates a fresh sandbox, leaves it stopped for inspection.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
source scripts/python.sh
name="${1:?Usage: scripts/sbx-smoke.sh NEW_NAME}"

sandbox() {
    "$python" ca env sbx "$@"
}

sandbox doctor
sandbox create "$name"
trap 'sandbox stop "$name"' EXIT
sandbox start "$name"
sandbox doctor "$name"
sandbox exec "$name" --wait -- touch /home/ca/check.txt
sandbox exec "$name" --name editor --timeout 120 -- kwrite /home/ca/check.txt
sandbox ca "$name" windows
sandbox ca "$name" execute --window editor <<'PY'
def run(ctx):
    path = '/home/ca/check.txt'
    before = ctx.snapshot_file(path)
    text = 'KWrite in a Docker Sandbox\n'
    ctx.paste(text)
    ctx.press('Ctrl+S')
    ctx.verify_file('fresh KWrite save', path, kind='text', after=before, expected_text=text)
PY
sandbox ca "$name" capture --window editor /home/ca/check.png
sandbox read "$name" /home/ca/check.png | "$python" -c '
import sys
from PIL import Image
with Image.open(sys.stdin.buffer, formats=["PNG"]) as image:
    image.load()
    print("Decoded KWrite capture", image.size)
'
sandbox stop "$name"
sandbox start "$name"
sandbox read "$name" /home/ca/check.txt | "$python" -c '
import sys
if sys.stdin.buffer.read() != b"KWrite in a Docker Sandbox\n":
    raise SystemExit("Saved text did not survive restart")
print("Checked saved text after restart")
'

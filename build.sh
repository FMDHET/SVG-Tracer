#!/bin/zsh
# Baut "dist/SVG Tracer.app" – eine eigenständige App, die ohne installiertes Python läuft.
set -euo pipefail
cd "$(dirname "$0")"

[ -d .venv ] || python3 -m venv .venv
./.venv/bin/pip -q install -r requirements.txt

rm -rf build dist
mkdir -p build
./.venv/bin/python packaging/make_icon.py build/icon.iconset
iconutil -c icns build/icon.iconset -o build/icon.icns

./.venv/bin/pyinstaller --noconfirm --log-level WARN \
  --distpath dist --workpath build/pyinstaller packaging/SVGTracer.spec
rm -rf "dist/SVG Tracer"

echo "Fertig: $(pwd)/dist/SVG Tracer.app"

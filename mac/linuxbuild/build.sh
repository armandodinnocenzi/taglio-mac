#!/bin/bash
# Assembla Taglio.app per Mac (chip Apple) da un computer Linux: Python per Mac gia' pronto,
# librerie per Mac da PyPI, FFmpeg per Mac, avvio compilato per Mac, firma locale (ad-hoc).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$ROOT/out"; rm -rf "$OUT"; mkdir -p "$OUT"; cd "$OUT"
APP="$OUT/Taglio.app"; C="$APP/Contents"
mkdir -p "$C/MacOS" "$C/Resources/app"

echo "== Python per Mac (python-build-standalone)"
URL=$(curl -fsSL -H "Authorization: Bearer ${GH_TOKEN:-}" https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest \
  | python3 -c "import json,sys,re; a=json.load(sys.stdin)['assets']; print([x['browser_download_url'] for x in a if re.search(r'cpython-3\.12\.\d+\+\d+-aarch64-apple-darwin-install_only\.tar\.gz$', x['name'])][0])")
echo "$URL"
curl -fsSL "$URL" -o py.tgz
tar -xzf py.tgz -C "$C/Resources"            # -> Contents/Resources/python
PY="$C/Resources/python"
SITE="$PY/lib/python3.12/site-packages"
ls "$PY/lib/libpython3.12.dylib"

echo "== Librerie per Mac"
pip download --no-deps -q -d purepkgs proxy_tools bottle typing_extensions openvino-telemetry packaging
pip install --no-deps --no-compile -q --target "$SITE" purepkgs/*
PLAT="--platform macosx_11_0_arm64 --platform macosx_12_0_arm64 --platform macosx_13_0_arm64 --platform macosx_14_0_arm64 --platform macosx_11_0_universal2 --platform macosx_10_9_universal2 --platform macosx_10_13_universal2"
pip install --no-deps --no-compile --only-binary=:all: $PLAT --python-version 3.12 --implementation cp --abi cp312 --abi abi3 --abi none -q --target "$SITE" \
  "pywebview==5.4" pyobjc-core pyobjc-framework-Cocoa pyobjc-framework-Quartz pyobjc-framework-WebKit pyobjc-framework-Security \
  pyobjc-framework-UniformTypeIdentifiers "openvino==2026.5.0" numpy pillow opencv-python-headless
ls "$SITE" | head -50

echo "== FFmpeg per Mac (chip Apple)"
mkdir -p "$C/Resources/app/bin"
curl -fsSL -o ff.zip "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip"
curl -fsSL -o fp.zip "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffprobe.zip"
unzip -o -q ff.zip -d "$C/Resources/app/bin"; unzip -o -q fp.zip -d "$C/Resources/app/bin"
chmod +x "$C/Resources/app/bin/ffmpeg" "$C/Resources/app/bin/ffprobe"
file "$C/Resources/app/bin/ffmpeg"

echo "== Codice di Taglio"
cp -R "$ROOT/app.py" "$ROOT/web" "$ROOT/ai" "$C/Resources/app/"
mkdir -p "$C/Resources/app/mac"; cp "$ROOT/mac/macmain.py" "$C/Resources/app/mac/"
cp "$ROOT/mac/taglio.icns" "$C/Resources/taglio.icns"

echo "== Avvio (compilato per Mac)"
pip install -q ziglang
python3 -m ziglang cc -target aarch64-macos -O2 -o "$C/MacOS/Taglio" "$ROOT/mac/linuxbuild/launcher.c"
file "$C/MacOS/Taglio"

cat > "$C/Info.plist" <<'PL'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Taglio</string>
  <key>CFBundleDisplayName</key><string>Taglio</string>
  <key>CFBundleIdentifier</key><string>it.taglio.app</string>
  <key>CFBundleExecutable</key><string>Taglio</string>
  <key>CFBundleIconFile</key><string>taglio</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.video</string>
  <key>CFBundleDocumentTypes</key>
  <array><dict>
    <key>CFBundleTypeName</key><string>Video</string>
    <key>CFBundleTypeRole</key><string>Viewer</string>
    <key>LSHandlerRank</key><string>Alternate</string>
    <key>LSItemContentTypes</key>
    <array>
      <string>public.movie</string><string>public.video</string><string>public.mpeg-4</string>
      <string>com.apple.quicktime-movie</string><string>public.avi</string><string>org.matroska.mkv</string>
      <string>org.webmproject.webm</string><string>public.mpeg-2-transport-stream</string><string>public.mpeg</string>
      <string>public.3gpp</string><string>com.microsoft.windows-media-wmv</string>
    </array>
  </dict></array>
</dict>
</plist>
PL

echo "== Pulizia"
# OpenVINO: servono solo i modelli IR e ONNX, tolgo i convertitori per altri formati (risparmio ~100 MB)
OV="$SITE/openvino"
rm -rf "$OV/frontend/jax" "$OV/frontend/paddle" "$OV/frontend/pytorch" "$OV/frontend/tensorflow" "$OV/tools" || true
rm -f "$OV"/libs/libopenvino_paddle_frontend* "$OV"/libs/libopenvino_pytorch_frontend* "$OV"/libs/libopenvino_tensorflow_frontend* \
      "$OV"/libs/libopenvino_tensorflow_lite_frontend* "$OV"/libs/libopenvino_jax_frontend* || true
find "$APP" -name "__pycache__" -prune -exec rm -rf {} + || true
rm -rf "$PY/include" "$PY/share" "$PY/lib/python3.12/test" "$PY/lib/python3.12/idlelib" "$PY/lib/python3.12/tkinter" "$PY/lib/tcl"* "$PY/lib/tk"* "$PY/lib/itcl"* "$PY/lib/thread"* || true

echo "== Firma locale (ad-hoc) con rcodesign"
RC=$(curl -fsSL -H "Authorization: Bearer ${GH_TOKEN:-}" "https://api.github.com/repos/indygreg/apple-platform-rs/releases?per_page=30" \
  | python3 -c "import json,sys; r=[x for x in json.load(sys.stdin) if x['tag_name'].startswith('apple-codesign/')][0]; print([a['browser_download_url'] for a in r['assets'] if a['name'].endswith('x86_64-unknown-linux-musl.tar.gz')][0])")
echo "$RC"; curl -fsSL "$RC" -o rc.tgz; mkdir rc; tar -xzf rc.tgz -C rc; RCS=$(find rc -name rcodesign -type f | head -1); chmod +x "$RCS"
cp -R "$ROOT/mac/Taglio Editor.app" "$OUT/"
# programmi e librerie senza firma: li firmo uno per uno (quelli gia' firmati restano come sono)
for f in "$C/Resources/app/bin/ffmpeg" "$C/Resources/app/bin/ffprobe"; do "$RCS" sign "$f" > /dev/null 2>&1 && echo "firmato $(basename "$f")" || echo "firma non necessaria/non riuscita: $f"; done
signed=0
for opts in "--exclude Contents/Resources/**" "--exclude **/libhwloc*" "--shallow" ""; do
  echo "-- provo: rcodesign sign $opts"
  rm -rf "$C/_CodeSignature"
  if "$RCS" sign $opts "$APP" > sign.log 2>&1; then signed=1; tail -3 sign.log; break; else tail -3 sign.log; fi
done
[ "$signed" = 1 ] || echo "ATTENZIONE: firma del pacchetto non riuscita (resta la firma dei singoli programmi)"
"$RCS" sign "$OUT/Taglio Editor.app" || true
"$RCS" verify "$C/MacOS/Taglio" || true

echo "== Pacchetto"
cp "$ROOT/mac/LEGGIMI - Installazione.txt" "$OUT/"
(cd "$OUT" && zip -qry "$ROOT/Taglio-Mac.zip" "Taglio.app" "Taglio Editor.app" "LEGGIMI - Installazione.txt")
ls -la "$ROOT/Taglio-Mac.zip"

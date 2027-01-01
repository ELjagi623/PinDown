#!/bin/sh
# Builds dist/PinDown.app and dist/PinDown-<version>-mac-apple-silicon.dmg. Needs a Mac with Apple silicon and Python 3.10 or newer.
set -e
[ "$(uname -m)" = arm64 ] || { echo "PinDown for the Mac needs Apple silicon."; exit 1; }
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller==6.22.3 pillow
version=$(sed -n 's/.*"\([0-9.]*\)".*/\1/p' app/__init__.py)
mkdir -p build/icon.iconset
for s in 16 32 128 256; do
  sips -z $s $s app/ui/icon.png --out build/icon.iconset/icon_${s}x${s}.png > /dev/null
  sips -z $((s * 2)) $((s * 2)) app/ui/icon.png --out build/icon.iconset/icon_${s}x${s}@2x.png > /dev/null
done
iconutil -c icns build/icon.iconset -o build/icon.icns
# Built on Windows by android\build.ps1. Without it, phones do not take part in torrents.
relay=""
[ -f app/native/relay.dex ] && relay="--add-data app/native/relay.dex:app/native" || echo "app/native/relay.dex is missing."
.venv/bin/python -m PyInstaller --noconfirm --clean --windowed --log-level ERROR --name PinDown --icon build/icon.icns \
  --osx-bundle-identifier app.pindown.mac --add-data "app/ui:app/ui" --add-data "app/strings.json:app" --add-data "app/libtorrent-license.txt:app" --add-data "extension:app/extension" \
  $relay --collect-submodules app.netdisk --exclude-module PIL --exclude-module tkinter pindown.py
app=dist/PinDown.app
dmg="dist/PinDown-$version-mac-apple-silicon.dmg"
plist="$app/Contents/Info.plist"
put() { /usr/libexec/PlistBuddy -c "Delete :$1" "$plist" 2> /dev/null || true; /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$plist"; }
put CFBundleShortVersionString string "$version"
put CFBundleVersion string "$version"
put LSMinimumSystemVersion string 12.0
put NSHumanReadableCopyright string "Copyright (C) 2026 PinDown contributors. GNU General Public License, version 3."
put NSLocalNetworkUsageDescription string "PinDown connects to your paired devices to download files together."
# pindown: links, with which the browser extension starts PinDown, see app/scheme.py
put CFBundleURLTypes array ""
put CFBundleURLTypes:0 dict ""
put CFBundleURLTypes:0:CFBundleURLName string app.pindown.mac
put CFBundleURLTypes:0:CFBundleURLSchemes array ""
put CFBundleURLTypes:0:CFBundleURLSchemes:0 string pindown
for l in en zh-Hans; do mkdir -p "$app/Contents/Resources/$l.lproj"; done
echo 'NSLocalNetworkUsageDescription = "PinDown 需要连接已配对的设备，以便协同下载文件。";' > "$app/Contents/Resources/zh-Hans.lproj/InfoPlist.strings"
cp LICENSE "$app/Contents/Resources/LICENSE.txt"
cp app/netdisk/LICENSE "$app/Contents/Resources/LICENSE-AGPL.txt"
cp THIRD_PARTY_NOTICES.md "$app/Contents/Resources/THIRD_PARTY_NOTICES.txt"
# Signed for this computer only: Apple's own signature needs a paid developer account.
codesign --force --deep --sign - "$app"
rm -rf build/dmg "$dmg"
mkdir -p build/dmg
cp -R "$app" build/dmg/
ln -s /Applications build/dmg/Applications
# In two steps, because this way no disk appears on the desktop meanwhile.
rm -f build/raw.dmg
hdiutil makehybrid -quiet -hfs -hfs-volume-name PinDown -o build/raw.dmg build/dmg
hdiutil convert -quiet build/raw.dmg -format UDZO -o "$dmg"
hdiutil verify -quiet "$dmg"
ls -l dist

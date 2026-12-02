#!/bin/zsh
# Build "Mako Helper.app" and install it to ~/Applications.
# macOS ties permissions to this app's signature: after a rebuild you may be asked again.
set -euo pipefail
ROOT="${0:A:h:h}"
APP="$ROOT/build/Mako Helper.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cp "$ROOT/helper/Info.plist" "$APP/Contents/Info.plist"
swiftc -O -swift-version 5 -o "$APP/Contents/MacOS/mako-helper" "$ROOT/helper/MakoHelper.swift" \
  -framework EventKit -framework UserNotifications
codesign --force --sign - --identifier com.mako.helper "$APP"
mkdir -p "$HOME/Applications"
rm -rf "$HOME/Applications/Mako Helper.app"
cp -R "$APP" "$HOME/Applications/Mako Helper.app"
echo "$HOME/Applications/Mako Helper.app"

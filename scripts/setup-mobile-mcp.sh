#!/bin/sh
# Local optional backend only. Does not configure Codex globally or touch a phone.
set -eu
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
mobile_root="$repo_root/.runtime/mobile-mcp"
mkdir -p "$mobile_root/bin" "$mobile_root/pair-records"
npm install --prefix "$mobile_root" --save-exact --ignore-scripts --no-audit --no-fund \
  --cache "$mobile_root/npm-cache" @mobilenext/mobile-mcp@1.0.14 go-ios@1.3.2
cat > "$mobile_root/bin/ios" <<'WRAPPER'
#!/bin/sh
set -eu
mobile_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
case "$(uname -s):$(uname -m)" in
  Darwin:arm64) ios_platform=darwin-arm64_darwin_arm64 ;;
  Darwin:x86_64) ios_platform=darwin-amd64_darwin_amd64 ;;
  *) echo 'iOS automation requires this project on macOS.' >&2; exit 1 ;;
esac
exec "$mobile_root/node_modules/go-ios/dist/go-ios-$ios_platform/ios" --tunnel-info-port=60105 "$@"
WRAPPER
cat > "$mobile_root/start-ios-tunnel.command" <<'TUNNEL'
#!/bin/sh
set -eu
mobile_root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$#" -ne 1 ]; then
  echo 'Usage: start-ios-tunnel.command IPHONE_UDID' >&2
  exit 1
fi
mkdir -p "$mobile_root/pair-records"
exec "$mobile_root/bin/ios" "--udid=$1" tunnel start --userspace \
  "--pair-record-path=$mobile_root/pair-records"
TUNNEL
chmod +x "$mobile_root/bin/ios" "$mobile_root/start-ios-tunnel.command"
node --version
if [ "$(uname -s)" = Darwin ]; then "$mobile_root/bin/ios" version; fi
echo 'Optional Mobile MCP installed locally. Appium remains the default.'

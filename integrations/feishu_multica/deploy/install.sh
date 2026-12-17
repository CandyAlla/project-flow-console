#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 2 ]]; then
  echo 'Usage: bash install.sh /absolute/install/dir /absolute/bridge-config.json' >&2
  exit 2
fi
bridge_root=$1
bridge_config=$2
bridge_python=$(command -v python3)
if [[ $(uname -s) != Linux ]]; then
  echo 'This unit installer requires Linux and systemd --user.' >&2
  exit 2
fi
command -v systemctl >/dev/null
for bridge_value in "$bridge_root" "$bridge_config" "$bridge_python" "$PATH"; do
  if [[ ! $bridge_value =~ ^[A-Za-z0-9_./:-]+$ ]]; then
    echo 'Use absolute paths without spaces or systemd expansion characters.' >&2
    exit 2
  fi
done
[[ $bridge_root = /* && $bridge_config = /* && -f $bridge_config ]]
cd "$bridge_root"
"$bridge_python" -m integrations.feishu_multica --config "$bridge_config" doctor
bridge_unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$bridge_unit_dir"
"$bridge_python" - "$bridge_root" "$bridge_config" "$bridge_python" "$PATH" "$bridge_unit_dir" <<'PY'
from pathlib import Path
import sys
root, config, python, path, target = sys.argv[1:]
template = (Path(root) / 'integrations/feishu_multica/deploy/pawdoku-prd-bridge.service.in').read_text()
for key, value in {'@INSTALL_DIR@':root,'@CONFIG@':config,'@PYTHON@':python,'@PATH@':path}.items():
    template = template.replace(key,value)
unit = Path(target) / 'pawdoku-prd-bridge.service'
if unit.exists() and unit.read_text() != template:
    raise SystemExit('Existing unit differs; stop service and inspect it before replacing.')
unit.write_text(template)
unit.chmod(0o600)
PY
systemctl --user daemon-reload
echo 'Installed. Start explicitly: systemctl --user enable --now pawdoku-prd-bridge.service'

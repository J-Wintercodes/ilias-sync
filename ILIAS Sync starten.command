#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h}
python_executable="$project_dir/.venv/bin/python"
config="$project_dir/config.yaml"

if [[ ! -x "$python_executable" ]]; then
  osascript -e 'display alert "ILIAS Sync" message "Die lokale Python-Umgebung wurde nicht gefunden." as critical'
  exit 1
fi

if [[ ! -f "$config" ]]; then
  osascript -e 'display alert "ILIAS Sync" message "Die Datei config.yaml wurde nicht gefunden." as critical'
  exit 1
fi

cd "$project_dir"
"$python_executable" -m ilias_sync --config "$config" menubar --background

#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h:h}
cd "$project_dir"

app_only=false
case ${1:-} in
  --app-only)
    app_only=true
    ;;
  "")
    ;;
  *)
    echo "Verwendung: $0 [--app-only]" >&2
    exit 2
    ;;
esac

app_version=$(.venv/bin/python -c 'from ilias_sync import __version__; print(__version__)')
build_arch=${ILIAS_SYNC_TARGET_ARCH:-$(uname -m)}
user_home=${HOME:?}
browser_cache=${PLAYWRIGHT_BROWSERS_PATH:-"$user_home/Library/Caches/ms-playwright"}
firefox_bundle=${ILIAS_SYNC_FIREFOX_BUNDLE:-}

if [[ -z "$firefox_bundle" ]]; then
  firefox_candidates=("$browser_cache"/firefox-*/firefox(N/))
  if (( ${#firefox_candidates} == 0 )); then
    echo "Playwright Firefox fehlt; Installation wird gestartet."
    .venv/bin/python -m playwright install firefox
    firefox_candidates=("$browser_cache"/firefox-*/firefox(N/))
  fi
  firefox_bundle=${firefox_candidates[-1]}
fi

firefox_executable="$firefox_bundle/Nightly.app/Contents/MacOS/firefox"
if [[ ! -x "$firefox_executable" ]]; then
  echo "Firefox-Binary nicht gefunden: $firefox_executable" >&2
  exit 1
fi
if ! file "$firefox_executable" | grep -q "$build_arch"; then
  echo "Firefox passt nicht zur Zielarchitektur $build_arch: $firefox_executable" >&2
  echo "Den Build auf einem $build_arch-Mac mit dort installiertem Playwright Firefox ausführen." >&2
  exit 1
fi

export ILIAS_SYNC_FIREFOX_BUNDLE="$firefox_bundle"
export ILIAS_SYNC_TARGET_ARCH="$build_arch"

icon_source="$project_dir/assets/ilias-sync.png"
icon_output="$project_dir/assets/ilias-sync.icns"
iconset_dir=$(mktemp -d "${TMPDIR:-/tmp}/ilias-sync-icon.XXXXXX")/ILIAS-Sync.iconset
mkdir -p "$iconset_dir"
for icon_size in 16 32 128 256 512; do
  sips -z "$icon_size" "$icon_size" "$icon_source" --out "$iconset_dir/icon_${icon_size}x${icon_size}.png" >/dev/null
  retina_size=$((icon_size * 2))
  sips -z "$retina_size" "$retina_size" "$icon_source" --out "$iconset_dir/icon_${icon_size}x${icon_size}@2x.png" >/dev/null
done
iconutil -c icns "$iconset_dir" -o "$icon_output"
rm -rf "${iconset_dir:h}"

.venv/bin/python -m PyInstaller --noconfirm --clean "ILIAS Sync.spec"

app_path="$project_dir/dist/ILIAS Sync.app"
browser_destination="$app_path/Contents/Resources/playwright-browsers/firefox"
mkdir -p "${browser_destination:h}"
ditto "$firefox_bundle" "$browser_destination"

signing_identity=${ILIAS_SYNC_CODESIGN_IDENTITY:--}
if [[ "$signing_identity" == "-" ]]; then
  codesign --force --deep --sign - "$app_path"
else
  codesign --force --deep --options runtime --timestamp --sign "$signing_identity" "$app_path"
fi
codesign --verify --deep --strict --verbose=2 "$app_path"

for forbidden_name in config.yaml sync.db playwright-storage-state.json; do
  if find "$app_path" -name "$forbidden_name" -print -quit | grep -q .; then
    echo "Sensible oder benutzerspezifische Datei im App-Bundle: $forbidden_name" >&2
    exit 1
  fi
done

if [[ ! -x "$app_path/Contents/Resources/playwright-browsers/firefox/Nightly.app/Contents/MacOS/firefox" \
   && ! -x "$app_path/Contents/Frameworks/playwright-browsers/firefox/Nightly.app/Contents/MacOS/firefox" ]]; then
  echo "Gebündeltes Firefox wurde im App-Bundle nicht gefunden." >&2
  exit 1
fi

if [[ "$app_only" == true ]]; then
  echo "App: $app_path"
  echo "App-only-Build abgeschlossen; keine DMG und kein ZIP erstellt."
  exit 0
fi

release_dir="$project_dir/dist/release"
mkdir -p "$release_dir"
dmg_path="$release_dir/ILIAS-Sync-$app_version-macos-$build_arch.dmg"
zip_path="$release_dir/ILIAS-Sync-$app_version-macos-$build_arch.zip"
staging_dir=$(mktemp -d "${TMPDIR:-/tmp}/ilias-sync-release.XXXXXX")
trap 'rm -rf "$staging_dir"' EXIT

ditto -c -k --keepParent "$app_path" "$zip_path"

notary_profile=${ILIAS_SYNC_NOTARY_PROFILE:-}
if [[ -n "$notary_profile" ]]; then
  if [[ "$signing_identity" == "-" ]]; then
    echo "Notarisierung erfordert ILIAS_SYNC_CODESIGN_IDENTITY." >&2
    exit 1
  fi
  xcrun notarytool submit "$zip_path" --keychain-profile "$notary_profile" --wait
  xcrun stapler staple "$app_path"
  ditto -c -k --keepParent "$app_path" "$zip_path"
fi

ditto "$app_path" "$staging_dir/ILIAS Sync.app"
ln -s /Applications "$staging_dir/Programme"
hdiutil create -volname "ILIAS Sync" -srcfolder "$staging_dir" -ov -format UDZO "$dmg_path"
shasum -a 256 "$dmg_path" "$zip_path" > "$release_dir/SHA256SUMS.txt"

echo "App: $app_path"
echo "DMG: $dmg_path"
echo "ZIP: $zip_path"
if [[ "$signing_identity" == "-" ]]; then
  echo "Hinweis: Ad-hoc signiert. Für warnungsfreie Weitergabe Developer-ID und Notarisierung verwenden."
fi

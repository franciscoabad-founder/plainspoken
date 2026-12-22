#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
case "$(uname -s)" in
  Darwin) name=Plainspoken-macOS-$(uname -m) ;;
  Linux) name=Plainspoken-Linux-x86_64 ;;
  *) exit 2 ;;
esac
root="$PWD/dist/$name"
mkdir -p "$root"
git archive HEAD app db web prompts config.py run.py requirements.txt settings.example.json LICENSE INTERVIEWS.md DESKTOP.md | tar -x -C "$root"
cp "$root/settings.example.json" "$root/settings.json"
cp packaging-desktop/launch.sh "$root/Plainspoken.command"
chmod +x "$root/Plainspoken.command"
export UV_PYTHON_INSTALL_DIR="$root/runtime"
uv python install --no-bin 3.12
python=$(uv python find 3.12)
python=$("$python" -c 'import os,sys; print(os.path.realpath(sys.executable))')
case "$python" in "$root"/*) ;; *) exit 3 ;; esac
uv pip install --python "$python" --break-system-packages -r "$root/requirements.txt"
# Only relative paths survive extraction on a different machine.
echo "${python#"$root"/}" > "$root/python-path"
# uv's minor-version alias is absolute and points back to the CI workspace.
find "$root/runtime" -maxdepth 1 -type l -delete
tar -C dist -czf "dist/$name.tar.gz" "$name"
mkdir -p "$RUNNER_TEMP/test installation"
tar -C "$RUNNER_TEMP/test installation" -xzf "dist/$name.tar.gz"
src="$PWD"
cd "$RUNNER_TEMP/test installation/$name"
test -x "./$(cat python-path)"
"./$(cat python-path)" -c 'import pathlib,sys; assert pathlib.Path(sys.executable).resolve().is_relative_to(pathlib.Path.cwd())'
"./$(cat python-path)" "$src/packaging-desktop/smoke.py" "$src/packaging-desktop/meeting.wav"

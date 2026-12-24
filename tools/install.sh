#!/usr/bin/env bash
# One-command install for Linux x86_64 (including WSL): Python environment, native mGBA and a
# `pokegent` launcher, all inside one private directory. Needs no root. Safe to run again: finished
# steps are kept. It downloads pinned, hash-checked artifacts and never touches a ROM or a save.
#
#   bash tools/install.sh            # installs to ~/.pokegent (or $POKEGENT_HOME)
#   ~/.pokegent/bin/pokegent play --rom /path/to/firered.gba
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
home="${POKEGENT_HOME:-$HOME/.pokegent}"
wheel=mgba-0.10.2-cp311-cp311-manylinux1_x86_64.whl
wheel_url="https://files.pythonhosted.org/packages/ef/35/e36389901864add5e02c23c548358a54c852e15a5b116d25157d1449c1c5/$wheel"
wheel_sha=bdfd9157e09041ebcbcde59a8bc3c82de6e70394552449b8f03e4e392adcadbd

fail() { echo "ERROR: $*" >&2; exit 1; }
[ "$(uname -s)-$(uname -m)" = Linux-x86_64 ] ||
  fail "needs Linux x86_64; on Windows run this inside WSL, for macOS see docs/getting-started/macos-native-notes.md"

mkdir -p "$home"
chmod 700 "$home"
home="$(cd "$home" && pwd)"
case "$home/" in "$repo"/*) fail "POKEGENT_HOME must be outside the checkout" ;; esac
PATH="$PATH:$HOME/.local/bin"
python="$home/venv/bin/python"

if [ ! -x "$python" ]; then
  echo "== Python 3.11 environment"
  if command -v uv >/dev/null; then
    uv venv --quiet --python 3.11 --seed "$home/venv"
  elif command -v python3.11 >/dev/null; then
    python3.11 -m venv "$home/venv"
  else
    fail "needs python3.11 or uv (https://docs.astral.sh/uv/)"
  fi
fi

if [ ! -e "$home/native/lib/libinih.so.1" ]; then # the last file the helper creates
  echo "== native mGBA library"
  if [ -e "$home/native" ]; then
    mv "$home/native" "$home/native.incomplete-$(date +%s)" # an interrupted earlier attempt
  fi
  bash "$repo/tools/setup_mgba_env.sh" "$home/native"
fi

if ! "$python" -c 'from importlib.metadata import version as v; assert v("mgba") == "0.10.2"' 2>/dev/null; then
  echo "== mGBA Python binding"
  mkdir -p "$home/downloads"
  curl --fail --silent --show-error --location --max-time 120 \
    --output "$home/downloads/$wheel" "$wheel_url"
  echo "$wheel_sha  $home/downloads/$wheel" | sha256sum --check --quiet
  "$python" -m pip install --quiet --disable-pip-version-check "$home/downloads/$wheel"
fi

echo "== Pokegent from $repo"
"$python" -m pip install --quiet --disable-pip-version-check -e "$repo[dashboard]" \
  >"$home/install.log" 2>&1 || { cat "$home/install.log" >&2; fail "pip install failed"; }

mkdir -p "$home/bin"
cat > "$home/bin/pokegent" <<LAUNCHER
#!/usr/bin/env bash
# Written by tools/install.sh. The library path stays private to this command.
export POKEGENT_HOME="\${POKEGENT_HOME:-$home}"
export LD_LIBRARY_PATH="$home/native/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "$home/venv/bin/pokegent" "\$@"
LAUNCHER
chmod 755 "$home/bin/pokegent"

LD_LIBRARY_PATH="$home/native/lib" "$python" -c 'import mgba.core' ||
  fail "mGBA does not load; missing host libraries are listed in docs/getting-started/native-install.md"
echo "Ready: $home/bin/pokegent play --rom /path/to/your/firered.gba"

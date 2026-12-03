#!/usr/bin/env bash
# HomeLoop demo launcher. First run: checks Python and llama.cpp, creates .venv, downloads the
# model (1.3 GB, checksum verified). Every run: starts demo/cli.py with the options you give it.
#
#   ./start.sh                              # interactive demo
#   ./start.sh --batch demo/cases.jsonl     # score the 35 test cases
#   ./start.sh --help                       # all demo options
#
# macOS and Linux (on Windows use WSL). Needs python3 3.10+, curl and llama.cpp's llama-server.
set -euo pipefail
cd "$(dirname "$0")"

MODEL_FILE="models/Qwen3-1.7B-Q4_K_M.gguf"   # demo/cli.py's default --model
MODEL_URL="https://huggingface.co/ggml-org/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q4_K_M.gguf"
MODEL_SHA256="d2387ca2dbfee2ffabce7120d3770dadca0b293052bc2f0e138fdc940d9bc7b5"
PYTHON="${PYTHON:-python3}"

say() { printf '==> %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
sha256() {
  if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

# ---- Python 3.10+
command -v "$PYTHON" >/dev/null || die "python3 not found. Install Python 3.10 or newer."
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || die "Python 3.10 or newer is needed, found $("$PYTHON" -V 2>&1). Set PYTHON=python3.12 (etc.) to pick another."

# ---- llama.cpp (llama-server)
if ! command -v llama-server >/dev/null; then
  if command -v brew >/dev/null && [[ -t 0 ]]; then
    read -r -p "llama-server (llama.cpp) is not installed. Install it now with 'brew install llama.cpp'? [y/N] " answer
    [[ "$answer" =~ ^[Yy]$ ]] || die "llama-server is needed. Install llama.cpp and run ./start.sh again."
    brew install llama.cpp
  else
    die "llama-server (llama.cpp) not found. Install it with 'brew install llama.cpp' (macOS/Linux),
       or download a release from https://github.com/ggml-org/llama.cpp/releases and put llama-server on your PATH."
  fi
fi

# ---- .venv with requirements.txt (reinstalled when the file changes)
if [[ ! -x .venv/bin/python ]]; then
  say "Creating .venv"
  "$PYTHON" -m venv .venv || die "could not create .venv (Debian/Ubuntu: sudo apt install python3-venv)"
fi
req_hash="$(sha256 requirements.txt)"
if [[ "$(cat .venv/.requirements.sha256 2>/dev/null || true)" != "$req_hash" ]]; then
  say "Installing Python packages"
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
  printf '%s\n' "$req_hash" > .venv/.requirements.sha256
fi

# ---- model (skipped when HOMELOOP_MODEL points to your own GGUF)
if [[ -z "${HOMELOOP_MODEL:-}" && ! -f "$MODEL_FILE" ]]; then
  command -v curl >/dev/null || die "curl not found; install it, or download $MODEL_URL to $MODEL_FILE yourself."
  mkdir -p models
  part="$MODEL_FILE.part"
  if [[ ! -f "$part" || "$(sha256 "$part")" != "$MODEL_SHA256" ]]; then
    say "Downloading Qwen3-1.7B Q4_K_M (1.3 GB, only once; an interrupted download resumes)"
    curl -L --fail --retry 3 -C - --progress-bar -o "$part" "$MODEL_URL" \
      || die "download failed. Run ./start.sh again to resume."
    say "Verifying checksum"
    if [[ "$(sha256 "$part")" != "$MODEL_SHA256" ]]; then
      rm -f "$part"
      die "checksum mismatch, deleted the download. Run ./start.sh again."
    fi
  fi
  mv "$part" "$MODEL_FILE"
fi

exec .venv/bin/python demo/cli.py "$@"

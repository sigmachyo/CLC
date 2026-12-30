#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if [[ ! -x .venv/bin/python ]]; then
  if command -v python3.12 >/dev/null; then
    python3.12 -m venv .venv
  elif command -v uv >/dev/null; then
    uv venv --python 3.12 --seed .venv
  elif command -v python3 >/dev/null && python3 -m venv private/bootstrap; then
    private/bootstrap/bin/python -m pip install uv
    private/bootstrap/bin/uv venv --python 3.12 --seed .venv
  else
    echo "Установите Python 3.12 для macOS с python.org и повторите запуск."
    exit 1
  fi
fi
if ! cmp -s requirements.txt .venv/kclc-installed; then
  .venv/bin/python -m pip install --prefer-binary -r requirements.txt
  cp requirements.txt .venv/kclc-installed
fi
.venv/bin/python showcase.py --init-only
if [[ "${1:-}" == "--check" ]]; then exit 0; fi
echo 'Сайт откроется на http://127.0.0.1:8000/  Остановить — Ctrl+C'
exec .venv/bin/python - <<'PY'
import os, socket, sys, threading, time, webbrowser
from urllib.request import urlopen
import subprocess
with socket.socket() as sock:
    try:
        sock.bind(("127.0.0.1",8000))
    except OSError:
        sys.exit("Порт 8000 занят. Остановите предыдущий запуск.")
server = subprocess.Popen([sys.executable,"showcase.py"])
try:
    for _ in range(90):
        if server.poll() is not None:
            sys.exit(server.returncode)
        try:
            with urlopen("http://127.0.0.1:8000/",timeout=1) as page:
                if b"brand/logo.png" in page.read():
                    webbrowser.open(page.url)
                    break
        except OSError:
            time.sleep(.5)
    sys.exit(server.wait())
except KeyboardInterrupt:
    pass
finally:
    if server.poll() is None:
        server.terminate()
        server.wait()
PY

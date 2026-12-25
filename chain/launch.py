#!/usr/bin/env python3
"""Единая точка запуска backend для start_windows.bat.

Запускает uvicorn и в фоне дожидается готовности сервера, после чего
выполняет идемпотентную инициализацию доменных средств (chain/bootstrap.py).
"""

from __future__ import annotations

import os
import secrets
import string
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / 'backend'

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    def load_dotenv(*_args, **_kwargs):
        return False

load_dotenv(ROOT / '.env')


def get_secret_key() -> str:
    key = (os.getenv('WEBUI_SECRET_KEY') or os.getenv('WEBUI_JWT_SECRET_KEY') or '').strip()
    if key:
        return key
    key_file = BACKEND / '.webui_secret_key'
    if key_file.exists():
        key = key_file.read_text(encoding='utf-8').strip()
        if key:
            return key
    alphabet = string.ascii_letters + string.digits
    key = ''.join(secrets.choice(alphabet) for _ in range(24))
    key_file.write_text(key, encoding='utf-8')
    return key


def main() -> int:
    if not (BACKEND / 'open_webui' / 'main.py').exists():
        print('Не найдено backend/open_webui/main.py — запускайте скрипт из репозитория Open WebUI.')
        return 2

    env = os.environ.copy()
    env.setdefault('PYTHONUNBUFFERED', '1')
    env['WEBUI_SECRET_KEY'] = get_secret_key()

    host = os.getenv('HOST', '0.0.0.0') or '0.0.0.0'
    port = os.getenv('PORT', '8080') or '8080'
    workers = os.getenv('UVICORN_WORKERS', '1') or '1'
    forwarded = os.getenv('FORWARDED_ALLOW_IPS', '*') or '*'
    ws_deflate = os.getenv('UVICORN_WS_PER_MESSAGE_DEFLATE', 'true') or 'true'
    # Передаём через окружение: click на Windows раскрывает '*' в списке аргументов как glob.
    env['FORWARDED_ALLOW_IPS'] = forwarded

    backend_cmd = [
        sys.executable,
        '-m',
        'uvicorn',
        'open_webui.main:app',
        '--host',
        host,
        '--port',
        port,
        '--workers',
        workers,
        '--ws',
        'auto',
        '--ws-per-message-deflate',
        ws_deflate,
    ]

    print(f'[backend] запуск http://localhost:{port}', flush=True)
    backend = subprocess.Popen(backend_cmd, cwd=str(BACKEND), env=env)

    init_script = ROOT / 'chain' / 'bootstrap.py'
    init_proc = None
    if init_script.exists():
        init_env = env.copy()
        init_env.setdefault('WEBUI_URL', f'http://127.0.0.1:{port}')
        init_proc = subprocess.Popen([sys.executable, str(init_script), '--wait', '240'], env=init_env)

    try:
        return backend.wait()
    except KeyboardInterrupt:
        print('\n[backend] остановка…', flush=True)
        return 0
    finally:
        if backend.poll() is None:
            backend.terminate()
            try:
                backend.wait(timeout=10)
            except subprocess.TimeoutExpired:
                backend.kill()
        if init_proc is not None and init_proc.poll() is None:
            init_proc.terminate()


if __name__ == '__main__':
    raise SystemExit(main())

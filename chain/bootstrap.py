#!/usr/bin/env python3
"""Первичная инициализация доменных средств кооперационной цепочки.

Скрипт идемпотентен: создаёт или обновляет инструменты, скиллы, базы знаний
и глобальные параметры модели в запущенном Open WebUI. Запускается
автоматически из start_windows.bat; повторный запуск не дублирует данные.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

try:
    import requests
except ImportError:  # pragma: no cover
    print('Не установлен пакет requests. Установите зависимости backend (requirements.txt).')
    raise SystemExit(2)

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    def load_dotenv(*_args, **_kwargs):
        return False

ROOT = Path(__file__).resolve().parent.parent
CHAIN_DIR = ROOT / 'chain'
ASSETS_FILE = CHAIN_DIR / 'instance' / 'assets.json'
DEFAULTS_FILE = CHAIN_DIR / 'instance' / 'defaults.json'
PROMPT_DIR = CHAIN_DIR / 'prompt'
TOOLS_DIR = CHAIN_DIR / 'tools'
SKILLS_DIR = CHAIN_DIR / 'skills'
KNOWLEDGE_DIR = CHAIN_DIR / 'knowledge'

load_dotenv(ROOT / '.env')
BASE_URL = (os.getenv('WEBUI_URL') or f"http://127.0.0.1:{os.getenv('PORT', '8080')}").rstrip('/')


class BootstrapError(RuntimeError):
    pass


def log(message: str) -> None:
    print(f'[chain-init] {message}', flush=True)


def wait_health(seconds: int) -> None:
    deadline = time.monotonic() + max(1, seconds)
    last_error = ''
    while time.monotonic() < deadline:
        try:
            response = requests.get(f'{BASE_URL}/health', timeout=3)
            if response.ok:
                return
            last_error = f'HTTP {response.status_code}'
        except requests.RequestException as exc:
            last_error = type(exc).__name__
        time.sleep(1.5)
    raise BootstrapError(
        f'Бэкенд {BASE_URL} не ответил за {seconds} с ({last_error}). '
        'Проверьте, что порт 8080 свободен и сервер запущен.'
    )


def signin() -> str:
    token = (os.getenv('WEBUI_API_KEY') or '').strip()
    if token:
        return token

    email = (os.getenv('WEBUI_ADMIN_EMAIL') or '').strip()
    password = os.getenv('WEBUI_ADMIN_PASSWORD') or ''
    if not email or not password:
        raise BootstrapError(
            'Не заданы WEBUI_ADMIN_EMAIL и WEBUI_ADMIN_PASSWORD в .env. '
            'Скопируйте .env.example в .env и заполните эти значения.'
        )

    response = requests.post(
        f'{BASE_URL}/api/v1/auths/signin',
        json={'email': email, 'password': password},
        timeout=60,
    )
    if response.status_code != 200:
        raise BootstrapError(
            'Не удалось войти под администратором из .env '
            f'(HTTP {response.status_code}). Проверьте WEBUI_ADMIN_EMAIL/WEBUI_ADMIN_PASSWORD; '
            'для уже созданной базы используйте её пароль администратора.'
        )
    data = response.json()
    token = data.get('token') or data.get('access_token')
    if not token:
        raise BootstrapError('Сервер не вернул токен администратора при входе.')
    return token


class Api:
    def __init__(self, token: str):
        self.base = BASE_URL
        self.session = requests.Session()
        self.session.headers.update({'Authorization': f'Bearer {token}'})

    def request(self, method: str, path: str, **kwargs):
        kwargs.setdefault('timeout', 120)
        response = self.session.request(method, self.base + path, **kwargs)
        return response

    def get_json(self, path: str, *, allow_missing: bool = False, **kwargs):
        response = self.request('GET', path, **kwargs)
        if allow_missing and response.status_code in (401, 404):
            return None
        if not response.ok:
            raise BootstrapError(f'GET {path}: HTTP {response.status_code}: {response.text[:300]}')
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def json(self, method: str, path: str, payload, **kwargs):
        response = self.request(method, path, json=payload, **kwargs)
        if not response.ok:
            raise BootstrapError(f'{method} {path}: HTTP {response.status_code}: {response.text[:300]}')
        return response.json() if response.content else None


def load_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def sync_tools(api: Api, assets: dict) -> None:
    for item in assets.get('tools', []):
        tool_id = item['id']
        content = (TOOLS_DIR / f'{tool_id}.py').read_text(encoding='utf-8').rstrip('\n')
        current = api.get_json(f'/api/v1/tools/id/{tool_id}', allow_missing=True)
        if not current:
            payload = {
                'id': tool_id,
                'name': item.get('name') or tool_id,
                'content': content,
                'meta': item.get('meta') or {'description': item.get('description') or ''},
                'access_control': None,
            }
            api.json('POST', '/api/v1/tools/create', payload)
            log(f'инструмент создан: {tool_id}')
            continue
        if (current.get('content') or '').strip() == content.strip():
            continue
        payload = {
            'id': tool_id,
            'name': current.get('name') or item.get('name') or tool_id,
            'content': content,
            'meta': current.get('meta') or item.get('meta') or {},
            'access_control': current.get('access_control'),
        }
        api.json('POST', f'/api/v1/tools/id/{tool_id}/update', payload)
        log(f'инструмент обновлён: {tool_id}')


def sync_skills(api: Api, assets: dict) -> None:
    for item in assets.get('skills', []):
        skill_id = item['id']
        folder = 'research_cycle' if skill_id == '-' else skill_id
        content = (SKILLS_DIR / folder / 'SKILL.md').read_text(encoding='utf-8').rstrip('\n')
        current = api.get_json(f'/api/v1/skills/id/{skill_id}', allow_missing=True)
        if not current:
            payload = {
                'id': skill_id,
                'name': item['name'],
                'description': item.get('description') or '',
                'content': content,
                'meta': item.get('meta') or {'i18n': {}, 'tags': []},
                'is_active': True,
            }
            api.json('POST', '/api/v1/skills/create', payload)
            log(f'скилл создан: {skill_id}')
            continue
        if (current.get('content') or '').strip() == content.strip():
            continue
        payload = {
            'id': skill_id,
            'name': current.get('name') or item['name'],
            'description': current.get('description') or item.get('description') or '',
            'content': content,
            'meta': current.get('meta') or item.get('meta') or {'i18n': {}, 'tags': []},
            'is_active': True,
            'expected_version_id': current.get('version_id'),
        }
        api.json('POST', f'/api/v1/skills/id/{skill_id}/update', payload)
        log(f'скилл обновлён: {skill_id}')


def find_knowledge(api: Api, name: str):
    data = api.get_json('/api/v1/knowledge/search', params={'query': name, 'page': 1}) or {}
    for item in data.get('items') or []:
        if item.get('name') == name:
            return item
    return None


def knowledge_file_names(api: Api, knowledge_id: str) -> set[str]:
    names: set[str] = set()
    page = 1
    while True:
        data = api.get_json(
            f'/api/v1/knowledge/{knowledge_id}/files',
            params={'page': page, 'limit': 1000},
        ) or {}
        items = data.get('items') or []
        for item in items:
            names.add(str(item.get('filename') or (item.get('meta') or {}).get('name') or ''))
        if len(items) < 1000:
            break
        page += 1
    return names


def expected_knowledge_files(kind: str) -> list[tuple[str, bytes, str]]:
    if kind == 'enterprises':
        first = KNOWLEDGE_DIR / 'enterprises' / 'predpriyatiya_v2.txt'
        second = KNOWLEDGE_DIR / 'enterprises' / 'perevozchiki.md'
        return [
            ('Предприятия.txt', first.read_bytes(), 'text/plain; charset=utf-8'),
            ('perevozchiki.md', second.read_bytes(), 'text/markdown; charset=utf-8'),
        ]
    archive = KNOWLEDGE_DIR / 'gost.zip'
    result = []
    with zipfile.ZipFile(archive) as zf:
        for name in sorted(zf.namelist()):
            if not name or name.endswith('/'):
                continue
            result.append((Path(name).name, zf.read(name), 'text/markdown; charset=utf-8'))
    return result


def upload_file(base: str, token: str, filename: str, content: bytes, content_type: str) -> str:
    mime = content_type or mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    last_error = ''
    for attempt in range(2):
        try:
            response = requests.post(
                f'{base}/api/v1/files/',
                params={'process': 'true', 'process_in_background': 'false'},
                files={'file': (filename, content, mime)},
                headers={'Authorization': f'Bearer {token}'},
                timeout=300,
            )
            if response.ok:
                file_id = response.json().get('id')
                if file_id:
                    return file_id
                last_error = 'сервер не вернул id файла'
            else:
                last_error = f'HTTP {response.status_code}: {response.text[:200]}'
        except requests.RequestException as exc:
            last_error = f'{type(exc).__name__}: {exc}'
    raise BootstrapError(f'Загрузка {filename}: {last_error}')


def upload_files_parallel(api: Api, token: str, files: list[tuple[str, bytes, str]], label: str, workers: int = 8) -> list[str]:
    total = len(files)
    results: dict[str, str] = {}
    completed = 0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, total))) as pool:
        futures = {
            pool.submit(upload_file, api.base, token, filename, content, content_type): filename
            for filename, content, content_type in files
        }
        for future in as_completed(futures):
            filename = futures[future]
            results[filename] = future.result()
            completed += 1
            if completed == 1 or completed % 25 == 0 or completed == total:
                log(f'загрузка {label}: {completed}/{total}')
    return [results[filename] for filename, _content, _content_type in files]


def add_files_to_knowledge(api: Api, knowledge_id: str, file_ids: list[str], *, label: str, chunk_size: int = 20) -> None:
    total = len(file_ids)
    for start in range(0, total, chunk_size):
        chunk = file_ids[start:start + chunk_size]
        payload = [{'file_id': file_id, 'directory_id': None} for file_id in chunk]
        response = api.json('POST', f'/api/v1/knowledge/{knowledge_id}/files/batch/add', payload, timeout=600)
        warnings = (response or {}).get('warnings') or {}
        if warnings:
            log(f'предупреждение при индексации {label}: {str(warnings)[:240]}')
        log(f'индексация {label}: {min(start + chunk_size, total)}/{total}')


def seed_knowledge(api: Api, token: str, assets: dict) -> dict[str, str]:
    ids: dict[str, str] = {}
    specs = [
        ('Предприятия-подрядчики', 'enterprises'),
        ('ГОСТы', 'gost'),
    ]
    descriptions = {item['name']: item.get('description') or '' for item in assets.get('knowledge', [])}

    for name, kind in specs:
        current = find_knowledge(api, name)
        if current:
            knowledge_id = current['id']
        else:
            created = api.json(
                'POST',
                '/api/v1/knowledge/create',
                {'name': name, 'description': descriptions.get(name) or name, 'access_grants': None},
            )
            knowledge_id = created['id']
            log(f'база знаний создана: {name}')
        ids[name] = knowledge_id

        expected = expected_knowledge_files(kind)
        existing = knowledge_file_names(api, knowledge_id)
        missing = [(filename, content, content_type) for filename, content, content_type in expected if filename not in existing]
        if not missing:
            continue
        log(f'{name}: добавление файлов {len(missing)} из {len(expected)} (первый запуск может занять несколько минут)')
        uploaded_ids = upload_files_parallel(api, token, missing, label=name)
        add_files_to_knowledge(api, knowledge_id, uploaded_ids, label=name)
        log(f'{name}: файлы добавлены ({len(missing)})')
    return ids


def apply_defaults(api: Api, knowledge_ids: dict[str, str]) -> None:
    defaults = load_json(DEFAULTS_FILE)
    metadata = defaults.get('metadata') or {}
    metadata['knowledge'] = [
        {'type': 'collection', 'id': knowledge_ids[name], 'name': name}
        for name in ('Предприятия-подрядчики', 'ГОСТы')
        if name in knowledge_ids
    ]
    prompt = (PROMPT_DIR / 'system_prompt.md').read_text(encoding='utf-8').rstrip('\n')
    params = dict(defaults.get('params') or {})
    params['system'] = prompt

    current = api.get_json('/api/v1/configs/models') or {}
    payload = {
        'DEFAULT_MODELS': current.get('DEFAULT_MODELS'),
        'DEFAULT_PINNED_MODELS': current.get('DEFAULT_PINNED_MODELS'),
        'MODEL_ORDER_LIST': current.get('MODEL_ORDER_LIST') or [],
        'DEFAULT_MODEL_METADATA': metadata,
        'DEFAULT_MODEL_PARAMS': params,
    }
    api.json('POST', '/api/v1/configs/models', payload)
    log('глобальные инструменты, скиллы, базы знаний и промпт применены')


def main() -> int:
    parser = argparse.ArgumentParser(description='Инициализация доменных средств кооперационной цепочки')
    parser.add_argument('--wait', type=int, default=0, help='ждать появления бэкенда указанное число секунд')
    args = parser.parse_args()

    try:
        if args.wait:
            wait_health(args.wait)
        assets = load_json(ASSETS_FILE)
        token = signin()
        api = Api(token)
        sync_tools(api, assets)
        sync_skills(api, assets)
        knowledge_ids = seed_knowledge(api, token, assets)
        apply_defaults(api, knowledge_ids)
        log('инициализация завершена')
        return 0
    except BootstrapError as exc:
        log(f'ошибка: {exc}')
        return 1
    except KeyboardInterrupt:
        log('прервано')
        return 130
    except Exception as exc:  # noqa: BLE001
        log(f'непредвиденная ошибка: {type(exc).__name__}: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

"""Логика предварительной подготовки кооперационной цепочки.

До утверждения плана чат и автомат цепочки не создаются. Модуль:
- проверяет форму и источники;
- разбирает CAD установленным инструментом `cad_analyzer` и использует
  извлечённый Open WebUI текст для PDF, таблиц и других документов;
- ведёт обсуждение и формирует план через выбранную бесплатную модель;
- после утверждения формирует системный промпт чата и переносит файлы.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from open_webui.models.chain_preparations import empty_preparation_data
from open_webui.models.config import Config
from open_webui.models.files import Files
from open_webui.storage.provider import Storage

log = logging.getLogger(__name__)

CHAIN_PREPARATION_MODEL = 'nvidia/nemotron-3.5-super-vl:free'
ALLOWED_PREPARATION_MODES = {'customer', 'state', 'small-production'}
CAD_EXTENSIONS = {'.stp', '.step', '.igs', '.iges'}
PDF_EXTENSIONS = {'.pdf'}
TABLE_EXTENSIONS = {'.csv', '.tsv', '.xlsx', '.xls', '.ods'}

MODE_LABELS = {
    'customer': 'сторонний заказчик',
    'state': 'государство',
    'small-production': 'малое производство',
}


class ChainPreparationError(Exception):
    pass


def normalize_form(raw: dict[str, Any] | None) -> dict[str, Any]:
    form = raw if isinstance(raw, dict) else {}
    discuss_raw = form.get('discuss') if isinstance(form.get('discuss'), dict) else {}

    def text(key: str) -> str:
        value = form.get(key)
        return value.strip() if isinstance(value, str) else ''

    def number(key: str) -> float | None:
        value = form.get(key)
        if value is None or value == '':
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed >= 0 else None

    depth_value = form.get('depth_level', 1)
    try:
        depth_level = int(depth_value)
    except (TypeError, ValueError):
        depth_level = 1
    if depth_level < 1:
        depth_level = 1

    return {
        'goal': text('goal'),
        'criterion': text('criterion'),
        'criterion_detail': text('criterion_detail'),
        'budget_mode': text('budget_mode'),
        'budget_rub': number('budget_rub'),
        'deadline_mode': text('deadline_mode'),
        'deadline_days': number('deadline_days'),
        'depth_level': depth_level,
        'depth_notes': text('depth_notes'),
        'description': text('description'),
        'discuss': {
            key: bool(discuss_raw.get(key, False))
            for key in ('goal', 'criterion', 'budget', 'deadline', 'depth')
        },
    }


def validate_form(form: dict[str, Any]) -> list[str]:
    """Вернуть список незаполненных или некорректных обязательных пунктов."""
    form = normalize_form(form)
    discuss = form['discuss']
    errors: list[str] = []

    if not discuss['goal'] and not form['goal']:
        errors.append('Укажите цель и желаемый результат или отметьте пункт «Обсудить».')
    if not discuss['criterion'] and form['criterion'] not in ('price', 'time'):
        errors.append('Выберите критерий «цена» или «срок» либо отметьте «Обсудить».')
    if not discuss['budget']:
        if form['budget_mode'] not in ('none', 'value'):
            errors.append('Укажите бюджет, выберите «без ограничения» или «Обсудить».')
        elif form['budget_mode'] == 'value' and form['budget_rub'] is None:
            errors.append('Укажите числовое значение бюджета или выберите «без ограничения».')
    if not discuss['deadline']:
        if form['deadline_mode'] not in ('none', 'value'):
            errors.append('Укажите предельный срок, выберите «без ограничения» или «Обсудить».')
        elif form['deadline_mode'] == 'value' and form['deadline_days'] is None:
            errors.append('Укажите срок в днях или выберите «без ограничения».')
    if not discuss['depth'] and form['depth_level'] < 1:
        errors.append('Глубина раскрытия должна быть не меньше одного уровня.')
    return errors


def validate_form_with_sources(form: dict[str, Any], sources: list[dict[str, Any]]) -> list[str]:
    form = normalize_form(form)
    errors = validate_form(form)
    if not form['description'] and not sources:
        errors.append('Приложите хотя бы один файл или опишите задачу текстом.')
    return errors


def normalize_form_for_storage(raw: dict[str, Any] | None) -> dict[str, Any]:
    return normalize_form(raw)


def _file_extension(name: str) -> str:
    return Path(name or '').suffix.lower()


def _source_kind(name: str) -> str:
    ext = _file_extension(name)
    if ext in CAD_EXTENSIONS:
        return 'cad'
    if ext in PDF_EXTENSIONS:
        return 'pdf'
    if ext in TABLE_EXTENSIONS:
        return 'table'
    return 'document'


def _finding(level: str, kind: str, text: str) -> dict[str, str]:
    return {'level': level, 'kind': kind, 'text': text}


def _status_from_findings(findings: list[dict[str, str]]) -> str:
    if any(item.get('level') == 'error' for item in findings):
        return 'error'
    if any(item.get('level') == 'warning' for item in findings):
        return 'warning'
    return 'ok'


def _read_text_file(path: str) -> str:
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        return handle.read()


def _cad_summary(report: dict[str, Any], filename: str) -> str:
    fmt = report.get('format') or 'CAD'
    assembly = report.get('assembly') if isinstance(report.get('assembly'), dict) else {}
    components = assembly.get('components') if isinstance(assembly.get('components'), list) else []
    root = assembly.get('root') or report.get('product_name') or report.get('file_name') or filename
    is_assembly = bool(assembly.get('is_assembly'))
    total = assembly.get('total_instances') or len(components)
    units = 'мм' if report.get('units_mm') else 'единицы не подтверждены как миллиметры'
    pieces = [f'{fmt}', f'изделие «{root}»', 'сборка' if is_assembly else 'деталь']
    pieces.append(f'позиций: {len(components)}, вхождений: {total}')
    pieces.append(f'единицы: {units}')
    materials = report.get('material_named') or []
    densities = report.get('density_g_cm3') or []
    if materials:
        pieces.append('материалы в файле: ' + ', '.join(str(item) for item in materials))
    if densities:
        pieces.append('плотности: ' + ', '.join(str(item) for item in densities) + ' г/см³')
    if not materials and not densities:
        pieces.append('материал и плотность в файле не указаны')
    return '; '.join(pieces)


async def _analyze_cad(text: str, filename: str) -> tuple[dict[str, Any], list[dict[str, str]]]:
    findings: list[dict[str, str]] = []
    try:
        from open_webui.utils.plugin import load_tool_module_by_id

        _, _, module = await load_tool_module_by_id('cad_analyzer')
        ext = _file_extension(filename)
        if ext in ('.stp', '.step'):
            report = module.parse_step(text)
        elif ext in ('.igs', '.iges'):
            report = module.parse_iges(text)
        else:
            head = text[:2000]
            report = (
                module.parse_step(text)
                if 'ISO-10303' in head or 'FILE_SCHEMA' in head
                else module.parse_iges(text)
            )
    except Exception as exc:
        findings.append(_finding('error', 'parse_error', f'Не удалось разобрать CAD-файл: {exc}'))
        return {'format': 'CAD', 'ok': False, 'error': str(exc)}, findings

    if not isinstance(report, dict):
        findings.append(_finding('error', 'parse_error', 'Разбор CAD вернул неожиданный результат.'))
        return {'format': 'CAD', 'ok': False}, findings

    if not report.get('ok'):
        error_text = report.get('error') or 'в файле не найдено распознаваемой структуры'
        findings.append(_finding('error', 'parse_error', f'CAD-файл не разобран: {error_text}'))
        return report, findings

    if not report.get('units_mm'):
        findings.append(
            _finding(
                'warning',
                'gap',
                'В заголовке файла единицы не подтверждены как миллиметры — проверьте размеры.',
            )
        )
    assembly = report.get('assembly') if isinstance(report.get('assembly'), dict) else {}
    components = assembly.get('components') if isinstance(assembly.get('components'), list) else []
    if not components:
        findings.append(_finding('warning', 'gap', 'В CAD-файле не найдено ни одной позиции состава.'))
    else:
        without_density = [str(c.get('name') or '?') for c in components if c.get('density_g_cm3') is None]
        without_material = [
            str(c.get('name') or '?') for c in components if not c.get('material_named')
        ]
        if without_material:
            findings.append(
                _finding(
                    'info',
                    'gap',
                    'Материал не назван в файле для позиций: ' + ', '.join(without_material),
                )
            )
        if without_density:
            findings.append(
                _finding(
                    'info',
                    'gap',
                    'Плотность не указана в файле для позиций: ' + ', '.join(without_density),
                )
            )
    summary = _cad_summary(report, filename)
    report['summary'] = summary
    report['source_file'] = filename
    return report, findings


async def analyze_source(file: Any) -> dict[str, Any]:
    """Разобрать один загруженный файл детерминированно."""
    filename = file.filename or 'файл'
    meta = file.meta or {}
    data = file.data or {}
    kind = _source_kind(filename)
    source: dict[str, Any] = {
        'id': file.id,
        'name': filename,
        'kind': kind,
        'content_type': meta.get('content_type') or '',
        'size': meta.get('size') or 0,
        'collection_name': meta.get('collection_name') or '',
        'status': 'pending',
        'summary': '',
        'findings': [],
        'details': {},
        'confirmed': False,
        'user_note': '',
    }

    if kind == 'cad':
        text = ''
        try:
            path = file.path
            if path:
                resolved = await asyncio.to_thread(Storage.get_file, path)
                text = await asyncio.to_thread(_read_text_file, resolved)
        except Exception:
            text = ''
        if not text:
            text = data.get('content') or ''
        if not text:
            source['status'] = 'error'
            source['summary'] = 'Содержимое CAD-файла недоступно.'
            source['findings'] = [
                _finding('error', 'read_error', 'Не удалось прочитать содержимое CAD-файла.')
            ]
            return source
        report, findings = await _analyze_cad(text, filename)
        source['details'] = report
        source['summary'] = report.get('summary') or _cad_summary(report, filename)
        source['findings'] = findings
        source['status'] = _status_from_findings(findings)
        return source

    extraction_status = data.get('status')
    content = data.get('content') if isinstance(data.get('content'), str) else ''
    if extraction_status in ('pending', 'processing'):
        source['status'] = 'pending'
        source['summary'] = 'Файл ещё обрабатывается: извлечение текста не завершено.'
        source['findings'] = [
            _finding('info', 'pending', 'Дождитесь завершения обработки файла.')
        ]
        return source
    if extraction_status == 'failed':
        error_text = data.get('error') or 'неизвестная ошибка извлечения'
        source['status'] = 'error'
        source['summary'] = f'Не удалось извлечь содержимое файла: {error_text}'
        source['findings'] = [
            _finding('error', 'read_error', f'Ошибка чтения файла: {error_text}')
        ]
        source['details'] = {'error': error_text}
        return source
    if not content.strip():
        source['status'] = 'error'
        source['summary'] = 'Текстовое содержимое файла не извлечено.'
        source['findings'] = [
            _finding('error', 'read_error', 'В файле не извлечён текст; проверьте файл или формат.')
        ]
        return source

    lines = content.splitlines()
    findings: list[dict[str, str]] = []
    if extraction_status and extraction_status != 'completed':
        findings.append(
            _finding('warning', 'parse_error', f'Статус обработки файла: {extraction_status}.')
        )
    if len(content.strip()) < 30:
        findings.append(_finding('warning', 'gap', 'Из файла извлечено очень мало текста.'))
    source['details'] = {
        'chars': len(content),
        'lines': len(lines),
        'preview': content[:1200],
        'extracted_text': content,
    }
    if kind == 'pdf':
        source['summary'] = f'PDF; извлечено {len(content)} символов, {len(lines)} строк.'
    elif kind == 'table':
        header = lines[0][:300] if lines else ''
        source['summary'] = (
            f'Таблица; извлечено {len(content)} символов, {len(lines)} строк.'
            + (f' Первая строка: {header}' if header else '')
        )
    else:
        source['summary'] = f'Документ; извлечено {len(content)} символов, {len(lines)} строк.'
    source['findings'] = findings
    source['status'] = _status_from_findings(findings)
    return source


async def get_accessible_file(file_id: str, user: Any) -> Any | None:
    file = await Files.get_file_by_id(file_id)
    if not file:
        return None
    if file.user_id == user.id or getattr(user, 'role', None) == 'admin':
        return file
    return None


def _source_review_context(sources: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for source in sources:
        block = [
            f'### {source.get("name")} (id={source.get("id")}, kind={source.get("kind")})',
            f'Статус: {source.get("status")}',
            f'Кратко: {source.get("summary")}',
        ]
        findings = source.get('findings') or []
        if findings:
            block.append('Находки:')
            for item in findings:
                block.append(f'- [{item.get("level")}] {item.get("text")}')
        details = source.get('details') or {}
        if source.get('kind') == 'cad':
            block.append('Разбор CAD (JSON):')
            block.append(json.dumps(details, ensure_ascii=False))
        elif details.get('extracted_text'):
            block.append('Извлечённый текст:')
            block.append(str(details.get('extracted_text')))
        blocks.append('\n'.join(block))
    return '\n\n'.join(blocks)


def _extract_json(text: str) -> dict[str, Any] | None:
    cleaned = (text or '').strip()
    if cleaned.startswith('```'):
        cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned, flags=re.I)
        cleaned = re.sub(r'\s*```$', '', cleaned)
    candidates = [cleaned]
    start, end = cleaned.find('{'), cleaned.rfind('}')
    if start >= 0 and end > start:
        candidates.append(cleaned[start : end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except (TypeError, ValueError):
            continue
    return None


async def _model_models(request: Any, user: Any = None):
    models = getattr(request.app.state, 'MODELS', None) or {}
    if CHAIN_PREPARATION_MODEL not in models:
        from open_webui.utils.models import get_all_models

        await get_all_models(request, user=user)
        models = getattr(request.app.state, 'MODELS', None) or {}
    if CHAIN_PREPARATION_MODEL not in models:
        raise ChainPreparationError(
            f'Модель подготовки недоступна: {CHAIN_PREPARATION_MODEL}'
        )
    return models


async def _run_model(
    request: Any,
    user: Any,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int = 4000,
    task: str = 'chain_preparation',
) -> str:
    from open_webui.utils.chat import generate_chat_completion
    from open_webui.utils.payload import apply_params_to_form_data

    models = await _model_models(request, user)
    task_config = await Config.get_many('task.model.params')
    task_model_params = task_config.get('task.model.params') or {}
    if not isinstance(task_model_params, dict):
        task_model_params = {}
    task_model_params = {
        key: value
        for key, value in task_model_params.items()
        if value is not None and value != ''
    }
    task_model_params.setdefault('max_tokens', max_tokens)
    payload = {
        'model': CHAIN_PREPARATION_MODEL,
        'messages': messages,
        'stream': False,
        # OpenRouter: без этого Nemotron тратит весь лимит на скрытое рассуждение.
        'reasoning': {'enabled': False},
        'metadata': {
            **(getattr(request.state, 'metadata', {}) or {}),
            'task': task,
        },
    }
    payload = apply_params_to_form_data(payload, models[CHAIN_PREPARATION_MODEL], task_model_params)

    from open_webui.utils.context_compaction import _response_text

    response = await generate_chat_completion(request, form_data=payload, user=user)
    if getattr(response, 'status_code', 200) >= 400:
        raise ChainPreparationError('Запрос к модели подготовки завершился ошибкой.')
    text = _response_text(response).strip()
    if not text:
        raise ChainPreparationError('Модель подготовки вернула пустой ответ.')
    return text


def _form_context(form: dict[str, Any], mode: str) -> str:
    form = normalize_form(form)
    discuss = form['discuss']
    lines = [
        f'Режим построения: {MODE_LABELS.get(mode, mode)}.',
        f'Цель и результат: {form["goal"] or "(обсудить)"}'
        + (' [отмечено «обсудить подробнее»]' if discuss['goal'] else ''),
        f'Критерий: {form["criterion"] or "(обсудить)"}'
        + (' [отмечено «обсудить подробнее»]' if discuss['criterion'] else ''),
    ]
    if form['criterion_detail']:
        lines.append(f'Уточнение критерия: {form["criterion_detail"]}')
    if discuss['budget']:
        budget_text = '(обсудить)'
    elif form['budget_mode'] == 'none':
        budget_text = 'без ограничения'
    elif form['budget_rub'] is not None:
        budget_text = f'{form["budget_rub"]:g} руб.'
    else:
        budget_text = '(не указано)'
    lines.append('Бюджет: ' + budget_text + (' [«обсудить подробнее»]' if discuss['budget'] else ''))
    if discuss['deadline']:
        deadline_text = '(обсудить)'
    elif form['deadline_mode'] == 'none':
        deadline_text = 'без ограничения'
    elif form['deadline_days'] is not None:
        deadline_text = f'{form["deadline_days"]:g} дн.'
    else:
        deadline_text = '(не указано)'
    lines.append('Предельный срок: ' + deadline_text + (' [«обсудить подробнее»]' if discuss['deadline'] else ''))
    lines.append(
        f'Начальная глубина раскрытия: {form["depth_level"]} уровень(я)'
        + (' [«обсудить подробнее»]' if discuss['depth'] else '')
    )
    if form['depth_notes']:
        lines.append(f'Пожелания по раскрытию: {form["depth_notes"]}')
    if form['description']:
        lines.append(f'Начальное описание пользователя:\n{form["description"]}')
    return '\n'.join(lines)


def _review_context(source_review: dict[str, Any] | None) -> str:
    if not source_review:
        return 'Сверка источников ещё не выполнена.'
    parts = [f'Итог сверки: {source_review.get("summary") or ""}']
    contradictions = source_review.get('contradictions') or []
    if contradictions:
        parts.append('Противоречия:')
        for item in contradictions:
            if isinstance(item, dict):
                parts.append(f'- {item.get("text") or item}')
            else:
                parts.append(f'- {item}')
    gaps = source_review.get('gaps') or []
    if gaps:
        parts.append('Пробелы и замечания:')
        for item in gaps:
            parts.append(f'- {item}')
    if source_review.get('error'):
        parts.append(f'Ошибка сверки: {source_review.get("error")}')
    return '\n'.join(parts)


def _preparation_context(data: dict[str, Any], mode: str, include_messages: bool = True) -> str:
    sections = [
        '### Форма пользователя',
        _form_context(data.get('form') or {}, mode),
        '### Проверка источников',
        _review_context(data.get('source_review')),
    ]
    sources = data.get('sources') or []
    if sources:
        sections.append('### Разбор источников')
        sections.append(_source_review_context(sources))
    if include_messages:
        messages = data.get('messages') or []
        if messages:
            sections.append('### Ход обсуждения')
            for item in messages:
                role = 'Пользователь' if item.get('role') == 'user' else 'Ассистент'
                sections.append(f'{role}: {item.get("content", "")}')
    return '\n\n'.join(sections)


async def review_sources(
    request: Any,
    user: Any,
    data: dict[str, Any],
    mode: str,
) -> dict[str, Any]:
    sources = data.get('sources') or []
    if not sources:
        return {'summary': 'Источников нет.', 'contradictions': [], 'gaps': [], 'checks': []}
    prompt = (
        'Ты проверяешь исходные данные для кооперационной цепочки. '
        'Не пересказывай всё, ищи только явные противоречия, ошибки и недостающие сведения.\n'
        'Верни строго JSON без markdown и пояснений:\n'
        '{"summary": "краткий итог", "contradictions": [{"text": "...", "sources": ["..."]}], '
        '"gaps": ["..."], "checks": ["..."]}\n'
        'Не выдумывай факты, которых нет в источниках. Пиши строго по-русски; '
        'сохраняй только технические обозначения и имена из источников. '
        'Не добавляй служебных фраз о конфиденциальности.\n\n'
        + _preparation_context(
            {**data, 'messages': []},
            mode,
            include_messages=False,
        )
    )
    text = await _run_model(
        request,
        user,
        [{'role': 'user', 'content': prompt}],
        max_tokens=3000,
        task='chain_preparation_sources_review',
    )
    parsed = _extract_json(text)
    if parsed is None:
        retry = await _run_model(
            request,
            user,
            [
                {
                    'role': 'user',
                    'content': prompt + '\n\nВерни только валидный JSON-объект, без текста вокруг.',
                }
            ],
            max_tokens=3000,
            task='chain_preparation_sources_review_retry',
        )
        parsed = _extract_json(retry)
    if parsed is None:
        raise ChainPreparationError('Сверка источников вернула ответ не в формате JSON.')
    contradictions = parsed.get('contradictions') if isinstance(parsed.get('contradictions'), list) else []
    gaps = parsed.get('gaps') if isinstance(parsed.get('gaps'), list) else []
    checks = parsed.get('checks') if isinstance(parsed.get('checks'), list) else []
    return {
        'summary': str(parsed.get('summary') or ''),
        'contradictions': contradictions,
        'gaps': [str(item) for item in gaps],
        'checks': [str(item) for item in checks],
    }


async def send_preparation_message(
    request: Any,
    user: Any,
    data: dict[str, Any],
    mode: str,
    message: str,
) -> list[dict[str, Any]]:
    message = (message or '').strip()
    if not message:
        raise ChainPreparationError('Введите сообщение.')
    messages = list(data.get('messages') or [])
    messages.append({'role': 'user', 'content': message, 'at': int(time.time())})

    system_prompt = (
        'Ты — ассистент предварительной подготовки кооперационной цепочки. '
        'Твоя задача — вместе с пользователем прийти к общему пониманию цели, ограничений, '
        'глубины раскрытия и исходных данных до начала построения. Не строй цепочку, '
        'не назначай подрядчиков и не выдумывай факты. Задавай по одному-два коротких вопроса, '
        'если чего-то не хватает; не переспрашивай уже известное. Помогай разрешать противоречия '
        'и явно фиксируй, когда нехватка данных согласована как пробел. '
        'Начальная глубина раскрытия — один уровень: обсуди с пользователем, какие элементы '
        'стоит покупать или раскрывать. Отвечай по-русски, кратко и по делу. '
        'Не используй инструменты и не добавляй служебных пометок.\n\n'
        + _preparation_context(data, mode, include_messages=False)
        + '\n\n### Текущий диалог\n'
        + '\n'.join(
            f'{("Пользователь" if item.get("role") == "user" else "Ассистент")}: {item.get("content", "")}'
            for item in messages
        )
    )
    reply = await _run_model(
        request,
        user,
        [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': message}],
        max_tokens=3500,
        task='chain_preparation_chat',
    )
    messages.append({'role': 'assistant', 'content': reply, 'at': int(time.time())})
    return messages


async def build_plan(
    request: Any,
    user: Any,
    data: dict[str, Any],
    mode: str,
) -> dict[str, Any]:
    prompt = (
        'Сформируй итоговый план предварительной подготовки кооперационной цепочки по форме, '
        'проверке источников и ходу обсуждения. План должен быть понятен пользователю и '
        'содержать только согласованные вещи. Если важное противоречие или вопрос остались '
        'неразрешёнными, поставь ready=false и перечисли их в open_issues. Если сведений не хватает '
        'и пользователь согласовал пробел, опиши его в gaps с согласованным решением. '
        'ready=true допустим, когда согласованы цель, критерий, ограничения, глубина раскрытия, '
        'работа с противоречиями и пробелы: отсутствующие цены поставщиков, точные марки материалов, '
        'наименование позиций и другие данные, которые собираются уже при построении цепочки, '
        'не блокируют подготовку, если пользователь согласился искать их на следующем этапе. '
        'Не выноси такие согласованные пробелы в open_issues. В open_issues оставляй только то, '
        'что действительно требует ответа пользователя до начала построения.\n'
        'Верни строго JSON без markdown и пояснений:\n'
        '{\n'
        '  "summary": "краткое резюме плана",\n'
        '  "goal": "...",\n'
        '  "criterion": "цена или срок",\n'
        '  "constraints": {"budget_rub": null, "deadline_days": null},\n'
        '  "depth": "согласованная глубина и решения по элементам",\n'
        '  "decisions": ["..."],\n'
        '  "source_findings": ["..."],\n'
        '  "resolved_contradictions": ["..."],\n'
        '  "gaps": [{"text": "...", "resolution": "..."}],\n'
        '  "open_issues": ["..."],\n'
        '  "ready": true\n'
        '}\n'
        'Пиши строго по-русски; сохраняй только технические обозначения и имена из источников. '
        'Не используй слова других языков и не добавляй служебных фраз о конфиденциальности. '
        'Не придумывай данные, которых нет в контексте.\n\n'
        + _preparation_context(data, mode, include_messages=True)
    )
    text = await _run_model(
        request,
        user,
        [{'role': 'user', 'content': prompt}],
        max_tokens=4000,
        task='chain_preparation_plan',
    )
    parsed = _extract_json(text)
    if parsed is None:
        retry = await _run_model(
            request,
            user,
            [
                {
                    'role': 'user',
                    'content': prompt + '\n\nВерни только валидный JSON-объект, без текста вокруг.',
                }
            ],
            max_tokens=4000,
            task='chain_preparation_plan_retry',
        )
        parsed = _extract_json(retry)
    if parsed is None:
        raise ChainPreparationError('План подготовки вернулся не в формате JSON.')

    constraints = parsed.get('constraints') if isinstance(parsed.get('constraints'), dict) else {}

    def clean_number(value: Any) -> float | int | None:
        if isinstance(value, bool) or value is None or value == '':
            return None
        try:
            parsed_number = float(value)
        except (TypeError, ValueError):
            return None
        return int(parsed_number) if parsed_number.is_integer() else parsed_number

    gaps: list[dict[str, str]] = []
    raw_gaps = parsed.get('gaps') if isinstance(parsed.get('gaps'), list) else []
    for item in raw_gaps:
        if isinstance(item, dict):
            gaps.append({'text': str(item.get('text') or ''), 'resolution': str(item.get('resolution') or '')})
        elif item:
            gaps.append({'text': str(item), 'resolution': ''})
    return {
        'summary': str(parsed.get('summary') or ''),
        'goal': str(parsed.get('goal') or ''),
        'criterion': str(parsed.get('criterion') or ''),
        'constraints': {
            'budget_rub': clean_number(constraints.get('budget_rub')),
            'deadline_days': clean_number(constraints.get('deadline_days')),
        },
        'depth': str(parsed.get('depth') or ''),
        'decisions': [str(item) for item in (parsed.get('decisions') or []) if item],
        'source_findings': [str(item) for item in (parsed.get('source_findings') or []) if item],
        'resolved_contradictions': [
            str(item) for item in (parsed.get('resolved_contradictions') or []) if item
        ],
        'gaps': gaps,
        'open_issues': [str(item) for item in (parsed.get('open_issues') or []) if item],
        'ready': bool(parsed.get('ready')),
        'generated_at': int(time.time()),
    }


async def get_base_system_prompt() -> str:
    default_params = await Config.get('models.default_params', {})
    if isinstance(default_params, dict):
        system = default_params.get('system')
        if isinstance(system, str) and system.strip():
            return system.strip()
    return ''


def _plan_context(plan: dict[str, Any]) -> str:
    lines = [
        f'Резюме: {plan.get("summary") or ""}',
        f'Цель: {plan.get("goal") or ""}',
        f'Критерий: {plan.get("criterion") or ""}',
    ]
    constraints = plan.get('constraints') or {}
    lines.append(
        'Ограничения: бюджет — '
        + (f'{constraints.get("budget_rub")} руб.' if constraints.get('budget_rub') is not None else 'без ограничения')
        + ', срок — '
        + (f'{constraints.get("deadline_days")} дн.' if constraints.get('deadline_days') is not None else 'без ограничения')
    )
    lines.append(f'Глубина раскрытия: {plan.get("depth") or ""}')
    for title, key in (
        ('Решения', 'decisions'),
        ('Находки по источникам', 'source_findings'),
        ('Разрешённые противоречия', 'resolved_contradictions'),
    ):
        values = plan.get(key) or []
        if values:
            lines.append(f'{title}:')
            for value in values:
                lines.append(f'- {value}')
    gaps = plan.get('gaps') or []
    if gaps:
        lines.append('Согласованные пробелы:')
        for item in gaps:
            if isinstance(item, dict):
                lines.append(f'- {item.get("text")}: {item.get("resolution")}')
    return '\n'.join(lines)


async def build_system_prompt_section(
    request: Any,
    user: Any,
    plan: dict[str, Any],
    data: dict[str, Any],
    mode: str,
) -> str:
    template = (
        'Заполни раздел системного промпта для чата построения кооперационной цепочки '
        'по согласованному плану предварительной подготовки.\n'
        'Верни только готовый раздел на русском, без markdown-ограждений и пояснений. '
        'Начни с заголовка «## Подготовленный план пользователя». В разделе явно зафиксируй '
        'цель, критерий, ограничения, глубину раскрытия, принятые решения, проверенные источники, '
        'согласованные пробелы и что исходные файлы уже разобраны на подготовке: не запускай '
        'повторный анализ этих файлов и используй результаты из этого раздела. '
        'Не отменяй общие правила построения и не добавляй выдуманных данных. '
        'Пиши строго по-русски; сохраняй технические обозначения и имена из источников. '
        'Не добавляй служебных фраз о конфиденциальности.\n\n'
        '### Согласованный план\n'
        + _plan_context(plan)
        + '\n\n### Проверенные источники (кратко)\n'
        + _review_context(data.get('source_review'))
        + '\n\nРежим: '
        + MODE_LABELS.get(mode, mode)
    )
    for attempt in range(2):
        text = (
            await _run_model(
                request,
                user,
                [{'role': 'user', 'content': template}],
                max_tokens=3500,
                task='chain_preparation_system_prompt',
            )
        ).strip()
        if len(text) >= 80 and ('подготовленный план' in text.lower() or '##' in text):
            return text
    raise ChainPreparationError('Не удалось сформировать системный промпт чата.')


def build_sources_system_block(data: dict[str, Any]) -> str:
    """Детерминированная выжимка разбора источников для системного промпта чата."""
    sources = data.get('sources') or []
    parts = ['## Результаты предварительной проверки источников']
    if not sources:
        parts.append('Файлы не прикладывались; исходные данные — описание пользователя из плана.')
    else:
        for source in sources:
            lines = [
                f'### {source.get("name")}',
                f'Тип: {source.get("kind")}; статус разбора: {source.get("status")}.',
                f'Кратко: {source.get("summary") or ""}',
            ]
            findings = source.get('findings') or []
            if findings:
                lines.append('Замечания:')
                for finding in findings:
                    lines.append(f'- [{finding.get("level")}] {finding.get("text")}')
            if source.get('user_note'):
                lines.append(f'Уточнение пользователя: {source.get("user_note")}')
            details = source.get('details') or {}
            if source.get('kind') == 'cad' and details:
                lines.append('Разбор CAD (JSON):')
                lines.append(json.dumps(details, ensure_ascii=False))
            elif details.get('preview'):
                lines.append('Фрагмент извлечённого текста:')
                lines.append(str(details.get('preview')))
            parts.append('\n'.join(lines))
    parts.append('### Сверка источников')
    parts.append(_review_context(data.get('source_review')))
    parts.append(
        'Исходные файлы уже разобраны на подготовке. Не запускай повторный анализ этих '
        'файлов и используй приведённые результаты и согласованный план.'
    )
    return '\n\n'.join(parts)


def _chat_title(data: dict[str, Any], plan: dict[str, Any]) -> str:
    base = (plan.get('goal') or (data.get('form') or {}).get('goal') or '').strip().splitlines()
    title = base[0].strip() if base else ''
    if not title:
        title = 'Кооперационная цепочка'
    return title[:80]


def _file_item(source: dict[str, Any]) -> dict[str, Any]:
    return {
        'type': 'file',
        'id': source.get('id'),
        'url': source.get('id'),
        'name': source.get('name') or 'файл',
        'collection_name': source.get('collection_name') or '',
        'content_type': source.get('content_type') or '',
        'size': source.get('size') or 0,
        'status': 'uploaded',
    }


async def create_chain_chat_from_preparation(
    user: Any,
    preparation: Any,
    data: dict[str, Any],
    system_prompt: str,
    plan: dict[str, Any],
):
    from open_webui.models.chats import ChatForm, Chats

    title = _chat_title(data, plan)
    sources = data.get('sources') or []
    chat_payload = {
        'title': title,
        'models': [CHAIN_PREPARATION_MODEL],
        'params': {'system': system_prompt},
        'history': {'messages': {}, 'currentId': None},
        'messages': [],
        'tags': [],
        'timestamp': int(time.time() * 1000),
        'files': [_file_item(source) for source in sources if source.get('id')],
    }
    meta = {
        'chain_mode': preparation.mode,
        'chain_preparation_id': preparation.id,
        'chain_system_prompt': system_prompt,
    }
    form = ChatForm(chat=chat_payload, meta=meta, variables={}, folder_id=None)
    chat = await Chats.insert_new_chat(str(uuid4()), user.id, form)
    if not chat:
        raise ChainPreparationError('Не удалось создать чат построения.')
    file_ids = [str(source['id']) for source in sources if source.get('id')]
    if file_ids:
        try:
            await Chats.insert_chat_files(chat.id, None, file_ids, user.id)
        except Exception:
            log.exception('Не удалось привязать файлы подготовки к чату %s', chat.id)
    return chat


def validate_for_discussion(data: dict[str, Any]) -> list[str]:
    form = normalize_form(data.get('form'))
    errors = validate_form_with_sources(form, data.get('sources') or [])
    for source in data.get('sources') or []:
        if source.get('status') == 'pending':
            errors.append(f'Файл «{source.get("name")}» ещё обрабатывается.')
    return errors


def validate_for_plan(data: dict[str, Any]) -> list[str]:
    errors = validate_for_discussion(data)
    for source in data.get('sources') or []:
        if source.get('status') in ('error', 'pending'):
            errors.append(f'Источник «{source.get("name")}» не разобран: сначала устраните проблему.')
    if data.get('sources'):
        review = data.get('source_review')
        if not review or review.get('error'):
            errors.append('Сверка источников не выполнена.')
    return errors


def validate_for_approval(data: dict[str, Any], plan: dict[str, Any] | None) -> list[str]:
    errors = validate_for_plan(data)
    for source in data.get('sources') or []:
        if not source.get('confirmed'):
            errors.append(f'Подтвердите разбор источника «{source.get("name")}».')
    if not plan:
        errors.append('Сначала сформируйте итоговый план.')
    else:
        if not plan.get('ready'):
            errors.append('План не готов: остались неразрешённые вопросы.')
        if plan.get('open_issues'):
            errors.append('План содержит неразрешённые вопросы: ' + '; '.join(plan['open_issues']))
    return errors


def apply_form_update(data: dict[str, Any], raw_form: dict[str, Any]) -> dict[str, Any]:
    data['form'] = normalize_form_for_storage(raw_form)
    data['plan'] = None
    return data


def attach_sources(data: dict[str, Any], new_sources: list[dict[str, Any]]) -> dict[str, Any]:
    existing = list(data.get('sources') or [])
    ids = {str(item.get('id')) for item in existing}
    for source in new_sources:
        if str(source.get('id')) not in ids:
            existing.append(source)
            ids.add(str(source.get('id')))
    data['sources'] = existing
    data['source_review'] = None
    data['plan'] = None
    return data


def update_source_confirmation(
    data: dict[str, Any],
    file_id: str,
    confirmed: bool | None,
    user_note: str | None,
) -> dict[str, Any]:
    found = False
    for source in data.get('sources') or []:
        if str(source.get('id')) == str(file_id):
            if confirmed is not None:
                source['confirmed'] = bool(confirmed)
            if user_note is not None:
                source['user_note'] = str(user_note)
                source['confirmed'] = True
            found = True
            break
    if not found:
        raise ChainPreparationError('Источник не найден в подготовке.')
    data['plan'] = None
    return data


def remove_source(data: dict[str, Any], file_id: str) -> dict[str, Any]:
    sources = [s for s in (data.get('sources') or []) if str(s.get('id')) != str(file_id)]
    if len(sources) == len(data.get('sources') or []):
        raise ChainPreparationError('Источник не найден в подготовке.')
    data['sources'] = sources
    data['source_review'] = None
    data['plan'] = None
    return data

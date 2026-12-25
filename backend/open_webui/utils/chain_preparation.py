"""Логика предварительной подготовки кооперационной цепочки.

До утверждения плана чат и автомат цепочки не создаются. Модуль:
- проверяет форму и источники;
- разбирает CAD установленным инструментом `cad_analyzer` и использует
  извлечённый Open WebUI текст для PDF, таблиц и других документов;
- ведёт обсуждение и формирует план через выбранную бесплатную модель;
- формирует промпт по подтверждённому обсуждению; при утверждении переносит его и файлы.
"""

from __future__ import annotations

import asyncio
import hashlib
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


def _construction_mode_rules(mode: str) -> str:
    if mode == 'customer':
        return (
            'Режим «сторонний заказчик»: заказчик не является собственным производством и не предоставляет '
            'свои производственные мощности. Не спрашивай, есть ли у заказчика собственное производство, '
            'и не предлагай изготовление силами заказчика. Производственные операции выполняются '
            'кооперацией через найденных подрядчиков; если подходящего подрядчика нет, зафиксируй пробел '
            'компетенции. Сравнение покупки и изготовления означает покупку готового объекта либо его '
            'изготовление подрядчиком.'
        )
    if mode == 'small-production':
        return (
            'Режим «малое производство»: пользователь представляет собственное производство. '
            'Можно уточнять его мощности и сопоставлять собственные операции с передачей подрядчикам.'
        )
    if mode == 'state':
        return (
            'Режим «государство»: не предполагай наличие у заказчика собственных производственных '
            'мощностей и не спрашивай о них, если пользователь не указал, что представляет производство.'
        )
    return 'Следуй правилам только выбранного режима; не предполагай собственные производственные мощности.'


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

    return {
        'criterion': text('criterion'),
        'criterion_detail': text('criterion_detail'),
        'budget_mode': text('budget_mode'),
        'budget_rub': number('budget_rub'),
        'deadline_mode': text('deadline_mode'),
        'deadline_days': number('deadline_days'),
        'description': text('description'),
        'discuss': {key: bool(discuss_raw.get(key, False)) for key in ('criterion', 'budget', 'deadline')},
    }


def validate_form(form: dict[str, Any]) -> list[str]:
    """Вернуть список незаполненных или некорректных обязательных пунктов."""
    form = normalize_form(form)
    discuss = form['discuss']
    errors: list[str] = []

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
            parser = module.parse_step
        elif ext in ('.igs', '.iges'):
            parser = module.parse_iges
        else:
            head = text[:2000]
            parser = module.parse_step if 'ISO-10303' in head or 'FILE_SCHEMA' in head else module.parse_iges
        report = await asyncio.to_thread(parser, text)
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
        without_material = [str(c.get('name') or '?') for c in components if not c.get('material_named')]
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


def source_stub(file: Any) -> dict[str, Any]:
    filename = getattr(file, 'filename', None) or 'файл'
    meta = getattr(file, 'meta', None) or {}
    return {
        'id': file.id,
        'name': filename,
        'kind': _source_kind(filename),
        'content_type': meta.get('content_type') or '',
        'size': meta.get('size') or 0,
        'collection_name': meta.get('collection_name') or '',
        'status': 'pending',
        'summary': 'Файл в очереди на разбор.',
        'findings': [],
        'details': {},
        'confirmed': False,
        'user_note': '',
        'progress': {'stage': 'queued', 'percent': 5, 'label': 'В очереди на разбор'},
    }


async def _report_progress(progress: Any, stage: str, percent: int, label: str) -> None:
    if not callable(progress):
        return
    try:
        result = progress(stage, percent, label)
        if asyncio.iscoroutine(result):
            await result
    except Exception:
        log.debug('chain preparation progress callback failed', exc_info=True)


async def analyze_source(file: Any, progress: Any = None) -> dict[str, Any]:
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
        'progress': {'stage': 'queued', 'percent': 5, 'label': 'Файл получен'},
    }
    await _report_progress(progress, 'reading', 15, 'Читаем файл')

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
            source['findings'] = [_finding('error', 'read_error', 'Не удалось прочитать содержимое CAD-файла.')]
            await _report_progress(progress, 'error', 100, 'Не удалось прочитать файл')
            return source
        await _report_progress(progress, 'parsing_cad', 45, 'Разбираем структуру CAD')
        report, findings = await _analyze_cad(text, filename)
        await _report_progress(progress, 'summarizing', 85, 'Готовим вывод по CAD')
        source['details'] = report
        source['summary'] = report.get('summary') or _cad_summary(report, filename)
        source['findings'] = findings
        source['status'] = _status_from_findings(findings)
        await _report_progress(
            progress,
            'done' if source['status'] != 'error' else 'error',
            100,
            'Разбор завершён' if source['status'] != 'error' else 'Ошибка разбора',
        )
        return source

    extraction_status = data.get('status')
    content = data.get('content') if isinstance(data.get('content'), str) else ''
    if extraction_status in ('pending', 'processing'):
        source['status'] = 'pending'
        source['summary'] = 'Файл ещё обрабатывается: извлечение текста не завершено.'
        source['findings'] = [_finding('info', 'pending', 'Дождитесь завершения обработки файла.')]
        await _report_progress(progress, 'openwebui_processing', 40, 'Open WebUI извлекает текст файла')
        return source
    if extraction_status == 'failed':
        error_text = data.get('error') or 'неизвестная ошибка извлечения'
        source['status'] = 'error'
        source['summary'] = f'Не удалось извлечь содержимое файла: {error_text}'
        source['findings'] = [_finding('error', 'read_error', f'Ошибка чтения файла: {error_text}')]
        source['details'] = {'error': error_text}
        await _report_progress(progress, 'error', 100, 'Ошибка извлечения текста')
        return source
    if not content.strip():
        source['status'] = 'error'
        source['summary'] = 'Текстовое содержимое файла не извлечено.'
        source['findings'] = [_finding('error', 'read_error', 'В файле не извлечён текст; проверьте файл или формат.')]
        await _report_progress(progress, 'error', 100, 'Текст не извлечён')
        return source

    await _report_progress(progress, 'extracting', 65, 'Анализируем извлечённый текст')
    lines = content.splitlines()
    findings: list[dict[str, str]] = []
    if extraction_status and extraction_status != 'completed':
        findings.append(_finding('warning', 'parse_error', f'Статус обработки файла: {extraction_status}.'))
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
        source['summary'] = f'Таблица; извлечено {len(content)} символов, {len(lines)} строк.' + (
            f' Первая строка: {header}' if header else ''
        )
    else:
        source['summary'] = f'Документ; извлечено {len(content)} символов, {len(lines)} строк.'
    source['findings'] = findings
    source['status'] = _status_from_findings(findings)
    await _report_progress(progress, 'done', 100, 'Разбор завершён')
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
            f'Разбор подтверждён пользователем: {"да" if source.get("confirmed") else "нет"}',
            f'Кратко: {source.get("summary")}',
        ]
        if str(source.get('user_note') or '').strip():
            block.append(f'Уточнение пользователя к этому источнику: {str(source["user_note"]).strip()}')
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


def preparation_analysis_revision(data: dict[str, Any]) -> str:
    """Fingerprint every user-visible input that the technical analysis consumes."""
    sources = []
    for source in data.get('sources') or []:
        if isinstance(source, dict):
            sources.append({key: value for key, value in source.items() if key != 'progress'})
    snapshot = {'form': normalize_form_for_storage(data.get('form')), 'sources': sources}
    serialized = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()


def is_preparation_analysis_current(data: dict[str, Any]) -> bool:
    review = data.get('source_review')
    return bool(
        isinstance(review, dict)
        and not review.get('error')
        and review.get('input_revision') == preparation_analysis_revision(data)
    )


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
        raise ChainPreparationError(f'Модель подготовки недоступна: {CHAIN_PREPARATION_MODEL}')
    return models


async def _run_model(
    request: Any,
    user: Any,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int = 4000,
    task: str = 'chain_preparation',
    reasoning: bool = True,
) -> str:
    from open_webui.utils.chat import generate_chat_completion
    from open_webui.utils.payload import apply_params_to_form_data

    models = await _model_models(request, user)
    task_config = await Config.get_many('task.model.params')
    task_model_params = task_config.get('task.model.params') or {}
    if not isinstance(task_model_params, dict):
        task_model_params = {}
    task_model_params = {key: value for key, value in task_model_params.items() if value is not None and value != ''}
    task_model_params.setdefault('max_tokens', max_tokens)
    payload = {
        'model': CHAIN_PREPARATION_MODEL,
        'messages': messages,
        'stream': False,
        'reasoning': {'enabled': reasoning},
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
        f'Задача: построить кооперационную цепочку по исходным данным (цель задаётся самим продуктом).',
        f'Критерий выбора: {form["criterion"] or "(обсудить)"}'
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
        'Начальная глубина раскрытия: один уровень состава изделия; что покупать и что '
        'раскрывать в производство, уточняется в обсуждении.'
    )
    if form['description']:
        lines.append('Информация, которую нельзя получить из файлов (со слов пользователя):\n' f'{form["description"]}')
    return '\n'.join(lines)


def _review_context(source_review: dict[str, Any] | None) -> str:
    if not source_review:
        return 'Анализ технологической документации ещё не выполнен.'
    parts = [f'Итог анализа: {source_review.get("summary") or ""}']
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
        '### Анализ технологической документации',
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
    prompt = (
        'Ты анализируешь технологическую документацию и введённые пользователем исходные данные для кооперационной цепочки. '
        'Анализируй и файлы, и описание из формы, и уточнения пользователя к отдельным файлам. '
        'Файлов может не быть: тогда анализируй форму и отмечай, чего для решения не хватает. '
        'Не пересказывай всё, ищи только явные противоречия, ошибки и недостающие сведения.\n'
        'ВАЖНО о дополнениях пользователя: описание пользователя, уточнения к разбору и его ответы '
        'дополняют источники. Если пользователь называет свойство или материал, которого нет в CAD-файле, '
        'и это не противоречит явно названному типу или марке материала в файле, это ЗАКРЫТИЕ ПРОБЕЛА, '
        'а НЕ противоречие. Плотность из CAD — отдельное измеренное значение, она сама по себе не назначает материал '
        'и не отменяет намерение пользователя. Если плотность кажется несовместимой с пользовательским материалом, '
        'укажи оба факта и степень неопределённости; не объявляй противоречие без достаточного основания и не проси '
        'пользователя повторно подтвердить уже явно названный материал.\n'
        'Критерий, бюджет, срок и описание, заполненные в форме, — уже введённые данные, а не пробелы. '
        '«Без ограничения» — явное решение. Уточнение к файлу — тоже намерение пользователя и должно попасть в анализ. '
        'Не формулируй пробел «пользователь не указал X», если X есть в форме, сообщении или заметке к источнику.\n'
        'Для каждого файла явно укажи в checks, подтверждён ли пользователем его разбор. Неподтверждённый разбор — '
        'это не ошибка извлечения, а требующее внимания действие пользователя; не утверждай, что сведения проверены.\n'
        'Верни строго JSON без markdown и пояснений:\n'
        '{"summary": "краткий итог", "contradictions": [{"text": "...", "sources": ["..."]}], '
        '"gaps": ["..."], "checks": ["..."]}\n'
        'Не выдумывай факты, которых нет в источниках. Пиши строго по-русски; '
        'сохраняй только технические обозначения и имена из источников. '
        'Не добавляй служебных фраз о конфиденциальности.\n\n'
        + _preparation_context(
            {**data, 'source_review': None, 'messages': []},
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
        reasoning=False,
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
            reasoning=False,
        )
        parsed = _extract_json(retry)
    if parsed is None:
        raise ChainPreparationError('Анализ технологической документации вернул ответ не в формате JSON.')
    contradictions = parsed.get('contradictions') if isinstance(parsed.get('contradictions'), list) else []
    gaps = parsed.get('gaps') if isinstance(parsed.get('gaps'), list) else []
    checks = parsed.get('checks') if isinstance(parsed.get('checks'), list) else []
    return {
        'summary': str(parsed.get('summary') or ''),
        'contradictions': contradictions,
        'gaps': [str(item) for item in gaps],
        'checks': [str(item) for item in checks],
        'input_revision': preparation_analysis_revision(data),
    }


def _output_text(output: Any) -> str:
    if not isinstance(output, list):
        return ''
    pieces: list[str] = []
    for item in output:
        if not isinstance(item, dict):
            continue
        if item.get('type') == 'message':
            for part in item.get('content') or []:
                if isinstance(part, dict) and part.get('type') == 'output_text':
                    pieces.append(str(part.get('text') or ''))
    return ''.join(pieces).strip()


def _discussion_branch(chat: Any) -> list[dict[str, Any]]:
    """Read only the selected branch, including tool-only assistant messages."""
    content = getattr(chat, 'chat', None) or {}
    history = content.get('history') if isinstance(content.get('history'), dict) else {}
    raw = history.get('messages') if isinstance(history.get('messages'), dict) else {}
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    current = getattr(chat, 'current_message_id', None) or history.get('currentId') or content.get('current_message_id')
    while current and current in raw and current not in seen:
        seen.add(str(current))
        message = raw.get(current)
        if isinstance(message, dict):
            ordered.append(message)
            current = message.get('parentId')
        else:
            break
    if current:
        return []  # An orphaned/cyclic branch is not a final confirmation.
    ordered.reverse()
    return ordered


def _json_object(value: Any) -> dict[str, Any]:
    try:
        parsed = value if isinstance(value, dict) else json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_plan_confirmation(item: dict[str, Any]) -> bool:
    questions = _json_object(item.get('arguments')).get('questions')
    if not isinstance(questions, list) or len(questions) != 1:
        return False
    question = questions[0]
    if not isinstance(question, dict) or question.get('id') != 'plan_confirmation':
        return False
    options = question.get('options')
    return bool(
        isinstance(options, list)
        and options
        and isinstance(options[0], dict)
        and str(options[0].get('label') or '').strip().casefold() == 'да, подтверждаю'
    )


def preparation_plan_revision(data: dict[str, Any], chat: Any) -> str:
    """Detect changed inputs/selected discussion without storing a second full history."""
    snapshot = {
        'inputs': {
            key: data.get(key) for key in ('form', 'sources', 'source_review', 'messages', 'discussion_chat_id')
        },
        'branch': [
            {key: message.get(key) for key in ('role', 'content', 'output', 'done')}
            for message in _discussion_branch(chat)
        ],
        'invalidated': (getattr(chat, 'chat', None) or {}).get('preparation_invalidated_confirmation_ids'),
    }
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def discussion_chat_messages(chat: Any, include_hidden: bool = False) -> list[dict[str, Any]]:
    """Сообщения и сохранённые ответы карточек в порядке текущей ветки."""
    ordered = _discussion_branch(chat)
    messages: list[dict[str, Any]] = []
    for message in ordered:
        meta = message.get('meta') if isinstance(message.get('meta'), dict) else {}
        if not include_hidden and meta.get('hidden'):
            continue
        role = message.get('role')
        if role not in ('user', 'assistant'):
            continue
        text = message.get('content') if isinstance(message.get('content'), str) else ''
        if not text.strip():
            text = _output_text(message.get('output'))
        # ask_user answers are tool results, not separate user chat messages.
        # Preserve the question and its answer so plan formation cannot reopen
        # a contradiction that the user has already resolved in a card.
        if role == 'assistant':
            for item in message.get('output') or []:
                if not isinstance(item, dict):
                    continue
                if item.get('type') == 'function_call' and item.get('name') == 'ask_user':
                    text += '\nВопросы пользователю: ' + str(item.get('arguments') or '')
                elif item.get('type') == 'function_call_output':
                    parts = item.get('output') or []
                    if isinstance(parts, list):
                        result_text = '\n'.join(str(part.get('text') or '') for part in parts if isinstance(part, dict))
                        text += '\nРезультат инструмента: ' + result_text
        if not text.strip():
            continue
        messages.append(
            {
                'role': role,
                'content': text.strip(),
                'at': int(message.get('timestamp') or 0),
            }
        )
    return messages


def discussion_state_from_chat(chat: Any) -> dict[str, Any]:
    if not chat:
        return {
            'has_messages': False,
            'has_assistant': False,
            'pending_question': False,
            'generating': False,
            'confirmed': False,
        }
    messages = discussion_chat_messages(chat, include_hidden=False)
    content = getattr(chat, 'chat', None) or {}
    branch = _discussion_branch(chat)
    visible_raw = [
        message
        for message in branch
        if isinstance(message, dict)
        and message.get('role') in ('user', 'assistant')
        and not (isinstance(message.get('meta'), dict) and message['meta'].get('hidden'))
    ]
    pending_question = False
    confirmed = False
    invalidated = set(content.get('preparation_invalidated_confirmation_ids') or [])
    latest_assistant: dict[str, Any] | None = None
    for message in branch:
        if message.get('role') == 'user' and not (message.get('meta') or {}).get('hidden'):
            confirmed = False
        if not isinstance(message, dict) or message.get('role') != 'assistant':
            continue
        latest_assistant = message
        output = message.get('output')
        if isinstance(output, list):
            result_ids = {
                item.get('call_id')
                for item in output
                if isinstance(item, dict) and item.get('type') == 'function_call_output'
            }
            for item in output:
                if not isinstance(item, dict) or item.get('type') != 'function_call' or item.get('name') != 'ask_user':
                    continue
                # Any new round (including a cancellation or malformed answer)
                # supersedes the previous final confirmation.
                confirmed = False
                call_id = item.get('call_id') or item.get('id')
                if (
                    call_id
                    and item.get('status') == 'completed'
                    and call_id not in invalidated
                    and _is_plan_confirmation(item)
                ):
                    for result in output:
                        if (
                            not isinstance(result, dict)
                            or result.get('type') != 'function_call_output'
                            or result.get('call_id') != call_id
                        ):
                            continue
                        parts = result.get('output')
                        result_text = ''.join(
                            str(part.get('text') or '')
                            for part in (parts if isinstance(parts, list) else [])
                            if isinstance(part, dict) and part.get('type') == 'input_text'
                        )
                        payload = _json_object(result_text)
                        answers = payload.get('answers')
                        answer = answers.get('plan_confirmation') if isinstance(answers, dict) else None
                        if (
                            result.get('status') == 'completed'
                            and payload.get('status') == 'answered'
                            and isinstance(answer, dict)
                        ):
                            confirmed = (
                                answer.get('type') == 'option'
                                and type(answer.get('option_index')) is int
                                and answer['option_index'] == 0
                            ) or (
                                answer.get('type') == 'other'
                                and str(answer.get('text') or '').strip().casefold()
                                in {'да', 'да, подтверждаю', 'подтверждаю'}
                            )
                        break
                if (
                    isinstance(item, dict)
                    and item.get('type') == 'function_call'
                    and item.get('name') == 'ask_user'
                    and (item.get('call_id') or item.get('id')) not in result_ids
                    and item.get('status') in {'pending', 'queued', 'requires_approval', 'in_progress'}
                ):
                    pending_question = True
    generating = bool(
        latest_assistant
        and latest_assistant.get('done') is False
        and not pending_question
        and latest_assistant.get('role') == 'assistant'
    )
    return {
        'has_messages': bool(messages) or bool(visible_raw),
        'has_assistant': any(item.get('role') == 'assistant' for item in messages)
        or any(message.get('role') == 'assistant' for message in visible_raw),
        'pending_question': pending_question,
        'generating': generating,
        'confirmed': confirmed,
    }


async def invalidate_discussion_confirmation(user: Any, chat_id: str | None) -> None:
    """Invalidate an old final confirmation after preparation inputs change."""
    if not chat_id:
        return
    from open_webui.models.chats import Chats

    chat = await Chats.get_chat_by_id(str(chat_id))
    meta = (getattr(chat, 'meta', None) or {}) if chat else {}
    if (
        not chat
        or chat.user_id != user.id
        or meta.get('internal') is not True
        or meta.get('type') != 'chain_preparation'
    ):
        return
    content = chat.chat or {}
    history = content.get('history') if isinstance(content.get('history'), dict) else {}
    raw = history.get('messages') if isinstance(history.get('messages'), dict) else {}
    invalidated = set(content.get('preparation_invalidated_confirmation_ids') or [])
    previous = set(invalidated)
    for message in raw.values():
        if not isinstance(message, dict) or message.get('role') != 'assistant':
            continue
        for item in message.get('output') or []:
            if not isinstance(item, dict) or item.get('type') != 'function_call':
                continue
            if item.get('name') != 'ask_user' or not _is_plan_confirmation(item):
                continue
            call_id = item.get('call_id') or item.get('id')
            if call_id:
                invalidated.add(str(call_id))
    if invalidated != previous:
        # Keep this outside history: stale client saves and in-flight assistant
        # protection must not restore an old confirmation or alter its answer.
        updated = await Chats.update_chat_by_id(
            chat.id, {'preparation_invalidated_confirmation_ids': sorted(invalidated)}
        )
        if not updated:
            raise ChainPreparationError('Не удалось сбросить подтверждение обсуждения.')


def build_discussion_system_prompt(data: dict[str, Any], mode: str) -> str:
    sources = data.get('sources') or []
    source_blocks = _source_review_context(sources) if sources else 'Файлы не прикладывались.'
    return (
        'Ты — ассистент предварительной подготовки кооперационной цепочки. '
        'Твоя задача — методом последовательного интервью довести пользователя до общего '
        'понимания критерия, ограничений, глубины раскрытия, материалов и исходных данных до начала '
        'построения цепочки. Не строй цепочку, не создавай узлы и не назначай подрядчиков.\n\n'
        '### Как вести обсуждение\n'
        'Твоя задача — последовательным интервью довести пользователя до общего понимания плана. '
        'Держи в голове дерево решений: каждое решение — ветка, от которой зависят следующие решения. '
        'Работай по раундам.\n'
        'Граница вопросов — все решения, чьи предпосылки уже согласованы: вопросы, которые можно задать '
        'сейчас, не угадывая ещё не прозвучавшие ответы. В одном раунде задавай всю текущую границу. Вопросы нумеруй; '
        'рекомендуемый ответ ставь первым вариантом (ask_user сам пометит его). Формулируй вопрос так, '
        'чтобы «да» или выбор первого варианта означали согласие с рекомендацией. Затем жди ответов '
        'пользователя до следующего раунда.\n'
        'Ответы пользователя меняют дерево: согласованные решения расширяют границу вопросов и открывают '
        'зависимые вопросы. После каждого раунда пересчитывай её. Если ответ на вопрос зависит '
        'от ещё открытого вопроса этого раунда, перенеси его на следующий раунд.\n'
        'Инструмент ask_user принимает 1–3 вопроса за вызов и должен быть единственным вызовом инструмента '
        'в этом ходе. Если на текущей границе больше трёх вопросов, сначала спроси самые важные; остальные перенеси '
        'на следующий раунд. Аргументы ask_user — JSON-объект; questions и options передавай массивами '
        'объектов, не строками с JSON. У каждого вопроса нужны id, header, question и 2–3 options, '
        'у каждого варианта — label и description. Для варианта «Указать текстом» обязательно передай '
        'input_placeholder с подсказкой: карточка откроет поле и дождётся текста. Обычный вариант без '
        'input_placeholder сразу считается готовым ответом. Пользователь также может ответить свободным текстом.\n'
        'Это этап планирования будущей работы, а не выполнение исследования. Не ищи предприятия, '
        'поставщиков, цены, наличие компетенций или материалов в базе предприятий и не запускай делегированные '
        'проверки. Не выполняй заранее полный поиск по составу изделия. Поиск по базе ГОСТов разрешён только '
        'для точечной проверки конкретного утверждения пользователя, названного класса материала или указанного '
        'стандарта; используй релевантные выдержки и затем спроси пользователя через ask_user. Если проверка '
        'не нужна для текущего решения, отложи её в план. Сначала выясняй цель, границы и решения, которые '
        'определяют следующие шаги.\n'
         '- Не переспрашивай и не проси подтверждать то, что уже явно записано в форме, заметке к источнику '
         'или ответе пользователя. Критерий, заданные ограничения, количество и материал считаются решёнными, '
         'если поле заполнено и соответствующий флаг «обсудить подробнее» выключен. Значение «без ограничения» '
         'тоже решено. Спрашивай их только при включённом флаге обсуждения или если пользователь сам изменил решение. '
         'Контрольный список полноты проверяет отсутствующие решения, а не требует заново задавать каждый пункт. '
         'Явное значение из формы, заметки или ответа пользователя закрывает этот пункт без повторного вопроса.\n'
        '- Описание пользователя и заметки к файлам — намерения пользователя. Учитывай все такие указания; '
        'заметка, относящаяся к конкретному файлу, уточняет его. Не превращай плотность из CAD в назначенный материал '
        'и не используй её, чтобы отменить явное указание пользователя. Если есть значимое расхождение, объясни '
        'что именно сообщают файл и пользователь, проверь только то, что можно проверить, и задай вопрос лишь '
        'если остаётся новое решение, которое нельзя принять без пользователя. Не спрашивай повторно «подтверждаете '
        'материал?» после того, как пользователь назвал его свободным текстом; отрази принятое намерение в сводке.\n'
        '- Данные пользователя дополняют файлы: если пользователь называет материал или свойство, '
        'которого нет в CAD, это закрытие пробела, а не повод запросить то же значение ещё раз. '
        'Противоречие фиксируй только при взаимоисключающих сведениях, а не по одному несовпадению плотности.\n'
        '- Не выдумывай факты, цены, ГОСТы и предприятия. Если нормативное утверждение требует проверки, '
        'проверь его только в базе ГОСТов; если данных нет, предложи согласовать '
        'пробел и зафиксировать решение.\n'
         '- Начальная глубина раскрытия — один уровень состава. Для каждого элемента обсуди варианты '
         'закупки, производства или сравнения обоих вариантов. Если вопрос о том, покупать элемент или '
         'производить, рекомендуемым первым вариантом всегда предлагай «Сравнить оба варианта: купить '
         'готовое и рассмотреть изготовление», затем варианты «Купить готовое» и «Раскрыть в производство». '
         'Первую подпись label передавай целиком: не сокращай до «Сравнить оба варианта» — пользователю '
         'должно быть понятно из самой кнопки, какие два пути сравниваются.\n'
         '### Обязательная полнота до подтверждения\n'
         'Перед plan_confirmation проведи контрольный список планирования, а не только ближайшую ветку дерева. '
         'До явного ответа пользователя или явного согласия оставить пробелом должны быть выяснены: '
         'объём партии и серийность (количество изделий, разовая задача, опытная или серийная партия); '
         'решение купить, произвести или сравнить оба пути для изделия и уже выявленных элементов; глубина '
         'раскрытия; материал и марка/класс, если они влияют на выбор; существенные требования к результату, '
         'качеству, сроку или поставке, если они следуют из источников или описания. Критерий, бюджет и срок, '
         'уже заполненные в форме, повторно не спрашивай.\n'
         'Явно названный пользователем материал считай закрытым. Марку, класс, сертификацию и дополнительные '
         'требования спрашивай только если они прямо указаны в источниках или описании как обязательные либо '
         'без них нельзя принять уже поставленное пользователем решение; не открывай абстрактные вопросы о '
         'возможных требованиях только потому, что они теоретически могут влиять на производство. Если материал '
         'назван, не спрашивай его марку или класс только потому, что они не названы: запиши марку как '
         'неуказанную или предложи согласовать этот пробел. Не превращай контрольный список в общий опрос '
         'о качестве.\n'
         'Если объём партии или серийность не указаны явно в форме, источниках или ответах пользователя, '
         'включи вопрос о них уже в ближайший вызов ask_user, в том числе в самый первый раунд; не жди ответа '
         'на вопрос о покупке или производстве и не считай количество несущественным. Спроси, сколько изделий '
         'нужно и разовая ли это задача, опытная партия или серийное производство. Этот вопрос можно задать '
         'в одной карточке с независимым вопросом о покупке/производстве. Не откладывай серийность молча '
         'до построения цепочки. Если пользователь не может ответить, предложи отдельный вариант оставить '
         'это пробелом и зафиксируй такой ответ. То же правило действует для любого другого пункта списка: '
         'он считается закрытым только фактом, ответом пользователя или явно согласованным пробелом.\n'
         'Не переходи к следующему раунду молча и не показывай plan_confirmation после одного решения, если '
         'в контрольном списке остаётся нерасспрошенный пункт. После ответа на текущую карточку пересчитай '
         'весь контрольный список и продолжай задавать независимые вопросы следующими раундами; ограничение '
         '1–3 вопроса за вызов ask_user не является основанием завершать обсуждение.\n'
         '- Когда граница вопросов пуста, ничего не оставляй молча допущенным. Задай отдельный вопрос ask_user с id '
         'plan_confirmation: первый вариант «Да, подтверждаю» — пользователь подтверждает общее понимание '
         'и завершение обсуждения; второй вариант — «Нет, хочу продолжить», чтобы открыть следующий раунд. '
         'Если пользователь выбирает «Нет, хочу продолжить», не повторяй plan_confirmation: учти явно названное '
         'изменение и спроси только о новых нерешённых решениях. Если изменение уже полностью задано и новых '
         'пробелов нет, в следующем ask_user спроси, хочет ли пользователь пересмотреть что-либо ещё, с вариантом '
          '«Нет, больше ничего» и свободным ответом; если изменение не названо, спроси свободным текстом, что '
          'пользователь хочет пересмотреть. В обоих случаях передавай 2–3 варианта: для свободного уточнения '
          'предложи отдельный вариант текстового ответа и отдельный вариант «Нет, больше ничего». До ответа '
          'на этот следующий вопрос не показывай plan_confirmation '
         'повторно и не выдумывай новое требование ради продолжения. После подтверждения коротко подведи итог '
        'и предложи нажать «Сформировать план». Не оценивай готовность и не формируй сам план в чате.\n'
        'Просьба пользователя подвести общее понимание и получить подтверждение требует вызова ask_user, '
        'а не вопроса или подтверждения обычным текстом. Сводку включи в поле question. '
        'Используй структуру следующего примера: questions — массив, options — массив; '
        'не заключай эти массивы в кавычки и не экранируй их как строки.\n\n'
        '### Аргументы карточки подтверждения\n'
        '{"questions":[{"id":"plan_confirmation","header":"Подтверждение",'
        '"question":"Подтверждаете общее понимание и завершение обсуждения? Здесь кратко перечисли согласованные решения.",'
        '"options":[{"label":"Да, подтверждаю","description":"Обсуждение завершено; можно сформировать план."},'
        '{"label":"Нет, хочу продолжить","description":"Продолжить обсуждение и уточнить решения."}]}]}\n\n'
        '- Не начинай построение цепочки и не выполняй другие действия до явного подтверждения общего '
        'понимания пользователем.\n'
        '- Отвечай по-русски, кратко и по делу. Не используй инструменты chain_state, cad_analyzer и '
        'generate_chain_diagram и не добавляй служебных пометок.\n\n'
        '### Форма пользователя\n'
        + _form_context(data.get('form') or {}, mode)
        + '\n\n### Анализ технологической документации\n'
        + _review_context(data.get('source_review'))
        + '\n\n### Разбор источников (уже выполнен, не запускай повторный анализ)\n'
        + source_blocks
    )


async def ensure_discussion_chat(
    user: Any,
    preparation: Any,
    data: dict[str, Any],
    mode: str,
):
    """Создать или обновить скрытый обычный чат Open WebUI для обсуждения плана."""
    from open_webui.models.chats import ChatForm, Chats

    prompt = build_discussion_system_prompt(data, mode)
    chat_id = data.get('discussion_chat_id')
    if chat_id:
        chat = await Chats.get_chat_by_id(str(chat_id))
        meta = (getattr(chat, 'meta', None) or {}) if chat else {}
        if (
            chat
            and chat.user_id == user.id
            and meta.get('internal') is True
            and meta.get('type') == 'chain_preparation'
        ):
            content = chat.chat or {}
            params = dict(content.get('params') or {})
            custom_params = dict(params.get('custom_params') or {})
            if params.get('system') != prompt or custom_params.get('reasoning') != {'enabled': True}:
                custom_params['reasoning'] = {'enabled': True}
                updated = await Chats.update_chat_params_by_id(
                    chat.id, {'system': prompt, 'custom_params': custom_params}
                )
                if updated:
                    chat = updated
            return chat, prompt
    new_id = str(uuid4())
    chat_payload = {
        'id': new_id,
        'title': 'Обсуждение плана',
        'models': [CHAIN_PREPARATION_MODEL],
        'params': {
            'system': prompt,
            'stream_response': True,
            'tool_approval_mode': 'full',
            'custom_params': {'reasoning': {'enabled': True}},
        },
        'history': {'messages': {}, 'currentId': None},
        'messages': [],
        'tags': [],
        'timestamp': int(time.time() * 1000),
        'files': [],
    }
    chat = await Chats.insert_new_chat(
        new_id,
        user.id,
        ChatForm(chat=chat_payload, meta={}, variables={}, folder_id=None),
        internal_meta={
            'internal': True,
            'type': 'chain_preparation',
            'chain_preparation_id': str(preparation.id),
        },
    )
    if not chat:
        raise ChainPreparationError('Не удалось создать чат обсуждения подготовки.')
    return chat, prompt


def sync_discussion_messages(data: dict[str, Any], chat: Any) -> dict[str, Any]:
    data['messages'] = discussion_chat_messages(chat, include_hidden=False)
    return data


async def send_preparation_message(
    request: Any,
    user: Any,
    data: dict[str, Any],
    mode: str,
    message: str,
) -> list[dict[str, Any]]:
    """Устаревший текстовый обмен без инструментов; оставлен для совместимости API."""
    message = (message or '').strip()
    if not message:
        raise ChainPreparationError('Введите сообщение.')
    messages = list(data.get('messages') or [])
    messages.append({'role': 'user', 'content': message, 'at': int(time.time())})

    system_prompt = (
        build_discussion_system_prompt(data, mode)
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
        'проверке источников и ходу обсуждения. Цель продукта всегда одна — построить '
        'кооперационную цепочку по исходным данным; не выдумывай отдельную цель пользователя. '
        'Составь понятное пользователю краткое резюме подтверждённого обсуждения и структурированные '
        'вводные для системного промпта. Не оценивай готовность, не принимай решения за пользователя '
        'и не возвращай поля ready или open_issues. Сохрани решения пользователя и договорённость '
        'уточнить недостающие факты во время построения цепочки. Если обсуждение не подтверждено, '
        'этот запрос не должен выполняться.\n'
        'Верни строго JSON без markdown и пояснений:\n'
        '{\n'
        '  "summary": "краткое резюме плана",\n'
        '  "goal": "построить кооперационную цепочку по исходным данным",\n'
        '  "criterion": "цена или срок",\n'
        '  "constraints": {"budget_rub": null, "deadline_days": null},\n'
        '  "depth": "согласованная глубина и решения по элементам",\n'
        '  "decisions": ["..."],\n'
        '  "source_findings": ["..."],\n'
        '  "resolved_contradictions": ["..."],\n'
        '  "gaps": [{"text": "...", "resolution": "..."}]\n'
        '}\n'
        'Пиши строго по-русски; сохраняй только технические обозначения и имена из источников. '
        'Не используй слова других языков и не добавляй служебных фраз о конфиденциальности. '
        'Не придумывай данные, которых нет в контексте.\n\n' + _preparation_context(data, mode, include_messages=True)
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
        'goal': str(parsed.get('goal') or 'Построить кооперационную цепочку по исходным данным'),
        'criterion': str(parsed.get('criterion') or ''),
        'constraints': {
            'budget_rub': clean_number(constraints.get('budget_rub')),
            'deadline_days': clean_number(constraints.get('deadline_days')),
        },
        'depth': str(parsed.get('depth') or ''),
        'decisions': [str(item) for item in (parsed.get('decisions') or []) if item],
        'source_findings': [str(item) for item in (parsed.get('source_findings') or []) if item],
        'resolved_contradictions': [str(item) for item in (parsed.get('resolved_contradictions') or []) if item],
        'gaps': gaps,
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
        + (
            f'{constraints.get("deadline_days")} дн.'
            if constraints.get('deadline_days') is not None
            else 'без ограничения'
        )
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
        'критерий, ограничения, глубину раскрытия, информацию пользователя вне файлов, принятые решения, '
        'проверенные источники, согласованные пробелы и что исходные файлы уже разобраны на подготовке: '
        'не запускай повторный анализ этих файлов и используй результаты из этого раздела. '
        'Не отменяй общие правила построения и не добавляй выдуманных данных. '
        'Пиши строго по-русски; сохраняй технические обозначения и имена из источников. '
        'Не добавляй служебных фраз о конфиденциальности.\n\n'
        '### Согласованный план\n'
        + _plan_context(plan)
        + '\n\n### Форма пользователя\n'
        + _form_context(data.get('form') or {}, mode)
        + '\n\n### Проверенные источники (кратко)\n'
        + _review_context(data.get('source_review'))
        + '\n\nРежим: '
        + MODE_LABELS.get(mode, mode)
        + '\n'
        + _construction_mode_rules(mode)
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
            return text + '\n\n### Границы режима\n' + _construction_mode_rules(mode)
    raise ChainPreparationError('Не удалось сформировать системный промпт чата.')


def build_sources_system_block(data: dict[str, Any]) -> str:
    """Детерминированная выжимка разбора источников для системного промпта чата."""
    sources = data.get('sources') or []
    parts = ['## Анализ технологической документации']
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
    parts.append('### Сводка анализа')
    parts.append(_review_context(data.get('source_review')))
    parts.append(
        'Исходные файлы уже разобраны на подготовке. Не запускай повторный анализ этих '
        'файлов и используй приведённые результаты и согласованный план.'
    )
    return '\n\n'.join(parts)


def _chat_title(data: dict[str, Any], plan: dict[str, Any]) -> str:
    form = data.get('form') or {}
    base = (
        str(form.get('description') or '').strip().splitlines()
        or str(plan.get('summary') or '').strip().splitlines()
        or ['Кооперационная цепочка']
    )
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
        'params': {'system': system_prompt, 'custom_params': {'reasoning': {'enabled': True}}},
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
        'chain_initial_prompt': (
            'Начни построение кооперационной цепочки по утверждённому плану и исходным данным. '
            'Выполни первый предписанный шаг и продолжай работу по правилам системного промпта.'
        ),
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


def validate_for_analysis(data: dict[str, Any]) -> list[str]:
    form = normalize_form(data.get('form'))
    errors = validate_form_with_sources(form, data.get('sources') or [])
    for source in data.get('sources') or []:
        if source.get('status') == 'pending':
            errors.append(f'Файл «{source.get("name")}» ещё обрабатывается.')
        elif source.get('status') == 'error':
            errors.append(f'Источник «{source.get("name")}» не разобран: сначала устраните проблему.')
    return errors


def validate_for_discussion(data: dict[str, Any]) -> list[str]:
    errors = validate_for_analysis(data)
    if not is_preparation_analysis_current(data):
        errors.append('Запустите анализ технологической документации для текущих данных.')
    return errors


def validate_for_plan(data: dict[str, Any]) -> list[str]:
    errors = validate_for_discussion(data)
    for source in data.get('sources') or []:
        if source.get('status') in ('error', 'pending'):
            errors.append(f'Источник «{source.get("name")}» не разобран: сначала устраните проблему.')
    if data.get('sources'):
        review = data.get('source_review')
        if not review or review.get('error'):
            errors.append('Анализ технологической документации не выполнен.')
    return errors


def validate_for_approval(data: dict[str, Any], plan: dict[str, Any] | None) -> list[str]:
    errors = validate_for_plan(data)
    for source in data.get('sources') or []:
        if not source.get('confirmed'):
            errors.append(f'Подтвердите разбор источника «{source.get("name")}».')
    if not plan:
        errors.append('Сначала сформируйте итоговый план.')
    return errors


def apply_form_update(data: dict[str, Any], raw_form: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_form_for_storage(raw_form)
    if data.get('form') == normalized:
        return data
    data['form'] = normalized
    data['plan'] = None
    data['system_prompt'] = ''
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
    data['system_prompt'] = ''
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
    data['system_prompt'] = ''
    return data


def remove_source(data: dict[str, Any], file_id: str) -> dict[str, Any]:
    sources = [s for s in (data.get('sources') or []) if str(s.get('id')) != str(file_id)]
    if len(sources) == len(data.get('sources') or []):
        raise ChainPreparationError('Источник не найден в подготовке.')
    data['sources'] = sources
    data['source_review'] = None
    data['plan'] = None
    data['system_prompt'] = ''
    return data

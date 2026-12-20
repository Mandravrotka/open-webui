"""API предварительной подготовки кооперационной цепочки.

Черновик подготовки не является чатом цепочки. Для обсуждения плана
используется скрытый обычный чат Open WebUI (с инструментами и базой знаний);
чат и автомат цепочки создаются только после явного утверждения плана.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from open_webui.constants import ERROR_MESSAGES
from open_webui.events import EVENTS, publish_event
from open_webui.models.chain_preparations import (
    ChainPreparationApproveResponse,
    ChainPreparationCreateForm,
    ChainPreparationDiscussionResponse,
    ChainPreparationListResponse,
    ChainPreparationModel,
    ChainPreparations,
)
from open_webui.models.chats import Chats
from open_webui.models.files import Files
from open_webui.utils.auth import get_verified_user
from open_webui.utils.chain_preparation import (
    ALLOWED_PREPARATION_MODES,
    ChainPreparationError,
    analyze_source,
    apply_form_update,
    attach_sources,
    build_plan,
    build_sources_system_block,
    build_system_prompt_section,
    create_chain_chat_from_preparation,
    discussion_state_from_chat,
    ensure_discussion_chat,
    get_accessible_file,
    get_base_system_prompt,
    invalidate_discussion_confirmation,
    preparation_plan_revision,
    remove_source,
    review_sources,
    send_preparation_message,
    source_stub,
    sync_discussion_messages,
    update_source_confirmation,
    validate_for_approval,
    validate_for_discussion,
    validate_for_plan,
)

log = logging.getLogger(__name__)
router = APIRouter()

_PREP_LOCKS: dict[str, asyncio.Lock] = {}


def _lock_for(preparation_id: str) -> asyncio.Lock:
    lock = _PREP_LOCKS.get(preparation_id)
    if lock is None:
        lock = asyncio.Lock()
        _PREP_LOCKS[preparation_id] = lock
    return lock


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)


async def _get_owned(id: str, user) -> ChainPreparationModel:
    preparation = await ChainPreparations.get_by_id_and_user(id, user.id)
    if not preparation:
        raise _not_found()
    return preparation


async def _get_draft(id: str, user) -> ChainPreparationModel:
    preparation = await _get_owned(id, user)
    if preparation.status != 'draft':
        raise _bad_request('Подготовка уже завершена и преобразована в чат.')
    return preparation


def _data_copy(preparation: ChainPreparationModel) -> dict:
    return copy.deepcopy(preparation.data or {})


async def _mutate_data(id: str, user_id: str, mutator, *, status: str | None = None):
    """Атомарно прочитать свежие данные, применить изменение и сохранить."""
    async with _lock_for(id):
        preparation = await ChainPreparations.get_by_id_and_user(id, user_id)
        if not preparation:
            return None
        if status is None and preparation.status != 'draft':
            raise _bad_request('Подготовка уже завершена и преобразована в чат.')
        data = copy.deepcopy(preparation.data or {})
        input_keys = ('form', 'sources', 'source_review')
        before_inputs = copy.deepcopy({key: data.get(key) for key in input_keys})
        result = mutator(data)
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, dict):
            data = result
        if before_inputs != {key: data.get(key) for key in input_keys}:
            await invalidate_discussion_confirmation(SimpleNamespace(id=user_id), data.get('discussion_chat_id'))
            data['plan'] = None
            data['system_prompt'] = ''
            data.pop('plan_revision', None)
        return await ChainPreparations.update_data(id, user_id, data, status=status)


async def _patch_source(id: str, user_id: str, file_id: str, patch: dict):
    def apply(data: dict):
        for source in data.get('sources') or []:
            if str(source.get('id')) == str(file_id):
                source.update(patch)
                if source.get('status') not in ('pending',):
                    source['confirmed'] = bool(source.get('confirmed', False))
                break
        return data

    return await _mutate_data(id, user_id, apply)


async def _get_discussion_chat(preparation: ChainPreparationModel, data: dict):
    chat_id = data.get('discussion_chat_id')
    chat = await Chats.get_chat_by_id(str(chat_id)) if chat_id else None
    if chat:
        meta = getattr(chat, 'meta', None) or {}
        if (
            chat.user_id != preparation.user_id
            or meta.get('internal') is not True
            or meta.get('type') != 'chain_preparation'
            or meta.get('chain_preparation_id') != preparation.id
        ):
            raise _not_found()
    return chat


async def _with_discussion_state(preparation: ChainPreparationModel | None):
    if preparation is None:
        return None
    data = copy.deepcopy(preparation.data or {})
    chat = await _get_discussion_chat(preparation, data)
    data['discussion_state'] = discussion_state_from_chat(chat)
    if data.get('plan_revision'):
        sync_discussion_messages(data, chat)
        if data['plan_revision'] != preparation_plan_revision(data, chat):
            data['plan'] = None
            data['system_prompt'] = ''
    return preparation.model_copy(update={'data': data})


async def _with_file_data(file, data: dict):
    try:
        return file.model_copy(update={'data': data})
    except Exception:
        clone = copy.copy(file)
        clone.data = data
        return clone


async def _wait_for_file_processing(file, progress, timeout: float = 240.0):
    """Ждать извлечение текста Open WebUI для PDF/таблиц, показывая этап."""
    if source_stub(file).get('kind') == 'cad':
        return file
    deadline = time.time() + timeout
    current = file
    while True:
        data = getattr(current, 'data', None) or {}
        state = data.get('status')
        if state not in ('pending', 'processing'):
            return current
        percent = 30 if state == 'pending' else 50
        label = (
            'Open WebUI: файл в очереди на извлечение текста'
            if state == 'pending'
            else 'Open WebUI извлекает текст файла'
        )
        await progress('openwebui_processing', percent, label)
        if time.time() >= deadline:
            return await _with_file_data(
                current,
                {
                    **data,
                    'status': 'failed',
                    'error': 'Open WebUI не завершил обработку файла за отведённое время.',
                },
            )
        await asyncio.sleep(0.8)
        refreshed = await Files.get_file_by_id(file.id)
        if refreshed:
            current = refreshed


@router.get('/', response_model=ChainPreparationListResponse)
async def list_chain_preparations(
    status_filter: str | None = Query('draft', alias='status'),
    user=Depends(get_verified_user),
):
    items = await ChainPreparations.list_by_user(user.id, status=status_filter)
    return ChainPreparationListResponse(items=items, total=len(items))


@router.post('/', response_model=ChainPreparationModel)
async def create_chain_preparation(
    form_data: ChainPreparationCreateForm,
    user=Depends(get_verified_user),
):
    mode = (form_data.mode or '').strip()
    if mode not in ALLOWED_PREPARATION_MODES:
        raise _bad_request('Неизвестный режим построения.')
    return await ChainPreparations.create(user.id, mode=mode)


@router.get('/{id}', response_model=ChainPreparationModel)
async def get_chain_preparation(
    id: str,
    user=Depends(get_verified_user),
):
    preparation = await _get_owned(id, user)
    return await _with_discussion_state(preparation)


@router.delete('/{id}')
async def delete_chain_preparation(
    id: str,
    user=Depends(get_verified_user),
):
    deleted = await ChainPreparations.delete(id, user.id)
    if not deleted:
        raise _not_found()
    return {'ok': True}


@router.patch('/{id}/form', response_model=ChainPreparationModel)
async def update_chain_preparation_form(
    id: str,
    form_data: dict,
    user=Depends(get_verified_user),
):
    await _get_draft(id, user)
    raw_form = form_data.get('form') if isinstance(form_data, dict) else {}

    def apply(data: dict):
        return apply_form_update(data, raw_form)

    updated = await _mutate_data(id, user.id, apply)
    if not updated:
        raise _not_found()
    return await _with_discussion_state(updated)


@router.post('/{id}/discussion', response_model=ChainPreparationDiscussionResponse)
async def start_chain_preparation_discussion(
    id: str,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    errors = validate_for_discussion(data)
    if errors:
        raise _bad_request(' '.join(errors))
    try:
        chat, _prompt = await ensure_discussion_chat(user, preparation, data, preparation.mode)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc

    def save_chat(current: dict):
        current['discussion_chat_id'] = chat.id
        return current

    updated = await _mutate_data(id, user.id, save_chat)
    if not updated:
        raise _not_found()
    state = discussion_state_from_chat(chat)
    return ChainPreparationDiscussionResponse(
        preparation=await _with_discussion_state(updated),
        chat_id=chat.id,
        needs_initial_prompt=not state['has_messages'],
        has_messages=state['has_messages'],
    )


@router.post('/{id}/sources', response_model=ChainPreparationModel)
async def add_chain_preparation_sources(
    id: str,
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    await _get_draft(id, user)
    raw_ids = form_data.get('file_ids') if isinstance(form_data, dict) else []
    file_ids = [str(item) for item in (raw_ids or []) if item]
    if not file_ids:
        raise _bad_request('Не выбрано ни одного файла.')

    files = []
    for file_id in file_ids:
        file = await get_accessible_file(file_id, user)
        if not file:
            raise _bad_request(f'Файл {file_id} не найден.')
        files.append(file)
    stubs = [source_stub(file) for file in files]

    def attach(data: dict):
        return attach_sources(data, copy.deepcopy(stubs))

    attached = await _mutate_data(id, user.id, attach)
    if not attached:
        raise _not_found()

    async def analyze_one(file, stub):
        async def progress(stage: str, percent: int, label: str):
            await _patch_source(
                id,
                user.id,
                stub['id'],
                {'progress': {'stage': stage, 'percent': max(0, min(100, int(percent))), 'label': label}},
            )

        try:
            ready_file = await _wait_for_file_processing(file, progress)
            result = await analyze_source(ready_file, progress=progress)
            if not isinstance(result, dict):
                result = {}
            patch = {key: value for key, value in result.items() if key not in ('id', 'confirmed', 'user_note')}
            patch['progress'] = {
                'stage': 'done' if patch.get('status') != 'error' else 'error',
                'percent': 100,
                'label': 'Разбор завершён' if patch.get('status') != 'error' else 'Ошибка разбора',
            }
            await _patch_source(id, user.id, stub['id'], patch)
        except Exception as exc:  # noqa: BLE001
            log.exception('Chain preparation source analysis failed: %s', stub['id'])
            await _patch_source(
                id,
                user.id,
                stub['id'],
                {
                    'status': 'error',
                    'summary': f'Не удалось разобрать файл: {exc}',
                    'findings': [{'level': 'error', 'kind': 'parse_error', 'text': f'Ошибка разбора: {exc}'}],
                    'details': {'error': str(exc)},
                    'progress': {'stage': 'error', 'percent': 100, 'label': 'Ошибка разбора'},
                },
            )

    await asyncio.gather(*(analyze_one(file, stub) for file, stub in zip(files, stubs)))

    latest = await ChainPreparations.get_by_id_and_user(id, user.id)
    if not latest:
        raise _not_found()
    data = _data_copy(latest)
    if data.get('sources'):
        source_ids = {str(item.get('id')) for item in data.get('sources') or []}
        try:
            review = await review_sources(request, user, data, latest.mode)
        except Exception as exc:  # noqa: BLE001
            log.warning('Chain preparation source review failed: %s', exc)
            review = {
                'summary': 'Сверка источников не выполнена.',
                'contradictions': [],
                'gaps': [],
                'checks': [],
                'error': str(exc),
            }

        def save_review(current: dict):
            current_ids = {str(item.get('id')) for item in current.get('sources') or []}
            if current_ids == source_ids:
                current['source_review'] = review
                current['plan'] = None
                current['system_prompt'] = ''
            return current

        latest = await _mutate_data(id, user.id, save_review) or latest
    return await _with_discussion_state(latest)


@router.post('/{id}/sources/review', response_model=ChainPreparationModel)
async def review_chain_preparation_sources(
    id: str,
    request: Request,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    if not data.get('sources'):
        raise _bad_request('В подготовке нет источников для сверки.')
    try:
        review = await review_sources(request, user, data, preparation.mode)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc

    def save_review(current: dict):
        current['source_review'] = review
        current['plan'] = None
        current['system_prompt'] = ''
        return current

    updated = await _mutate_data(id, user.id, save_review)
    if not updated:
        raise _not_found()
    return await _with_discussion_state(updated)


@router.patch('/{id}/sources/{file_id}', response_model=ChainPreparationModel)
async def update_chain_preparation_source(
    id: str,
    file_id: str,
    form_data: dict,
    user=Depends(get_verified_user),
):
    await _get_draft(id, user)
    confirmed = form_data.get('confirmed') if isinstance(form_data, dict) else None
    user_note = form_data.get('user_note') if isinstance(form_data, dict) else None

    def apply(data: dict):
        return update_source_confirmation(data, file_id, confirmed, user_note)

    try:
        updated = await _mutate_data(id, user.id, apply)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    if not updated:
        raise _not_found()
    return await _with_discussion_state(updated)


@router.delete('/{id}/sources/{file_id}', response_model=ChainPreparationModel)
async def delete_chain_preparation_source(
    id: str,
    file_id: str,
    request: Request,
    user=Depends(get_verified_user),
):
    await _get_draft(id, user)

    def apply(data: dict):
        return remove_source(data, file_id)

    try:
        removed = await _mutate_data(id, user.id, apply)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    if not removed:
        raise _not_found()
    data = _data_copy(removed)
    if data.get('sources'):
        source_ids = {str(item.get('id')) for item in data.get('sources') or []}
        try:
            review = await review_sources(request, user, data, removed.mode)
        except Exception as exc:  # noqa: BLE001
            log.warning('Chain preparation source review failed after removal: %s', exc)
            review = {
                'summary': 'Сверка источников не выполнена.',
                'contradictions': [],
                'gaps': [],
                'checks': [],
                'error': str(exc),
            }

        def save_review(current: dict):
            current_ids = {str(item.get('id')) for item in current.get('sources') or []}
            if current_ids == source_ids:
                current['source_review'] = review
                current['plan'] = None
                current['system_prompt'] = ''
            return current

        removed = await _mutate_data(id, user.id, save_review) or removed
    return await _with_discussion_state(removed)


@router.post('/{id}/chat', response_model=ChainPreparationModel)
async def chat_chain_preparation(
    id: str,
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    """Устаревший текстовый обмен; интерфейс использует обычный чат Open WebUI."""
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    await invalidate_discussion_confirmation(user, data.get('discussion_chat_id'))
    message = form_data.get('message') if isinstance(form_data, dict) else ''
    errors = validate_for_discussion(data)
    if errors:
        raise _bad_request(' '.join(errors))
    try:
        messages = await send_preparation_message(request, user, data, preparation.mode, str(message or ''))
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc

    def save_messages(current: dict):
        current['messages'] = messages
        current['plan'] = None
        current['system_prompt'] = ''
        return current

    updated = await _mutate_data(id, user.id, save_messages)
    if not updated:
        raise _not_found()
    return updated


@router.post('/{id}/plan', response_model=ChainPreparationModel)
async def plan_chain_preparation(
    id: str,
    request: Request,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    discussion_chat = await _get_discussion_chat(preparation, data)
    if discussion_chat:
        sync_discussion_messages(data, discussion_chat)
    errors = validate_for_plan(data)
    if errors:
        raise _bad_request(' '.join(errors))
    discussion_state = discussion_state_from_chat(discussion_chat)
    if not discussion_state.get('confirmed'):
        raise _bad_request('Сначала завершите обсуждение и подтвердите общее понимание плана.')
    if discussion_state.get('pending_question') or discussion_state.get('generating'):
        raise _bad_request('Дождитесь завершения текущего вопроса или ответа ассистента.')
    revision = preparation_plan_revision(data, discussion_chat)
    try:
        plan = await build_plan(request, user, data, preparation.mode)
        base_prompt = await get_base_system_prompt()
        if not base_prompt:
            raise ChainPreparationError('Не найден базовый системный промпт цепочки.')
        section = await build_system_prompt_section(request, user, plan, data, preparation.mode)
        system_prompt = base_prompt.rstrip() + '\n\n' + section.strip() + '\n\n' + build_sources_system_block(data)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc

    async def save_plan(current: dict):
        latest_chat = await _get_discussion_chat(preparation, current)
        if latest_chat:
            sync_discussion_messages(current, latest_chat)
        if preparation_plan_revision(current, latest_chat) != revision:
            raise _bad_request('Исходные данные или обсуждение изменились. Сформируйте план заново.')
        current['messages'] = data.get('messages') or []
        current['plan'] = plan
        current['system_prompt'] = system_prompt
        current['plan_revision'] = revision
        return current

    updated = await _mutate_data(id, user.id, save_plan)
    if not updated:
        raise _not_found()
    return updated


@router.post('/{id}/approve', response_model=ChainPreparationApproveResponse)
async def approve_chain_preparation(
    id: str,
    request: Request,
    user=Depends(get_verified_user),
):
    async with _lock_for(id):
        return await _approve_chain_preparation(id, request, user)


async def _approve_chain_preparation(id: str, request: Request, user):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    plan = data.get('plan')
    errors = validate_for_approval(data, plan)
    if errors:
        raise _bad_request(' '.join(errors))

    async def check_revision():
        if not data.get('plan_revision'):
            return  # Compatibility with drafts formed before revision tracking.
        chat = await _get_discussion_chat(preparation, data)
        sync_discussion_messages(data, chat)
        state = discussion_state_from_chat(chat)
        if (
            not state.get('confirmed')
            or state.get('pending_question')
            or state.get('generating')
            or preparation_plan_revision(data, chat) != data['plan_revision']
        ):
            raise _bad_request('Обсуждение изменилось. Завершите его и сформируйте план заново.')

    await check_revision()
    try:
        system_prompt = str(data.get('system_prompt') or '').strip()
        if not system_prompt:
            # Старые черновики, созданные до переноса формирования промпта в /plan.
            base_prompt = await get_base_system_prompt()
            if not base_prompt:
                raise ChainPreparationError('Не найден базовый системный промпт цепочки.')
            section = await build_system_prompt_section(request, user, plan, data, preparation.mode)
            system_prompt = base_prompt.rstrip() + '\n\n' + section.strip() + '\n\n' + build_sources_system_block(data)
        await check_revision()
        chat = await create_chain_chat_from_preparation(user, preparation, data, system_prompt, plan)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc

    data['system_prompt'] = system_prompt
    data['chat_id'] = chat.id
    data['approved_at'] = int(time.time())
    updated = await ChainPreparations.update_data(id, user.id, data, status='approved')
    if not updated:
        raise _not_found()
    try:
        await publish_event(
            request,
            EVENTS.CHAT_CREATED,
            actor=user,
            subject_id=chat.id,
            data={'title': chat.title, 'folder_id': chat.folder_id},
        )
    except Exception:
        log.exception('Failed to publish chain preparation chat event')
    return ChainPreparationApproveResponse(preparation=updated, chat_id=chat.id)

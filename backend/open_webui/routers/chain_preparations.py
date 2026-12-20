"""API предварительной подготовки кооперационной цепочки.

Черновик подготовки не является чатом. Чат и автомат цепочки создаются
только после явного утверждения плана.
"""

from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from open_webui.constants import ERROR_MESSAGES
from open_webui.events import EVENTS, publish_event
from open_webui.models.chain_preparations import (
    ChainPreparationApproveResponse,
    ChainPreparationCreateForm,
    ChainPreparationListResponse,
    ChainPreparationModel,
    ChainPreparations,
)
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
    get_accessible_file,
    get_base_system_prompt,
    remove_source,
    review_sources,
    send_preparation_message,
    update_source_confirmation,
    validate_for_approval,
    validate_for_discussion,
    validate_for_plan,
)

log = logging.getLogger(__name__)
router = APIRouter()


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
    import copy

    return copy.deepcopy(preparation.data or {})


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
    return await _get_owned(id, user)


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
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    data = apply_form_update(data, form_data.get('form') if isinstance(form_data, dict) else {})
    updated = await ChainPreparations.update_data(id, user.id, data)
    if not updated:
        raise _not_found()
    return updated


@router.post('/{id}/sources', response_model=ChainPreparationModel)
async def add_chain_preparation_sources(
    id: str,
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    raw_ids = form_data.get('file_ids') if isinstance(form_data, dict) else []
    file_ids = [str(item) for item in (raw_ids or []) if item]
    if not file_ids:
        raise _bad_request('Не выбрано ни одного файла.')
    data = _data_copy(preparation)
    new_sources = []
    for file_id in file_ids:
        file = await get_accessible_file(file_id, user)
        if not file:
            raise _bad_request(f'Файл {file_id} не найден.')
        new_sources.append(await analyze_source(file))
    data = attach_sources(data, new_sources)
    if data.get('sources'):
        try:
            data['source_review'] = await review_sources(request, user, data, preparation.mode)
        except Exception as exc:
            log.warning('Chain preparation source review failed: %s', exc)
            data['source_review'] = {
                'summary': 'Сверка источников не выполнена.',
                'contradictions': [],
                'gaps': [],
                'checks': [],
                'error': str(exc),
            }
    updated = await ChainPreparations.update_data(id, user.id, data)
    if not updated:
        raise _not_found()
    return updated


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
        data['source_review'] = await review_sources(request, user, data, preparation.mode)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    data['plan'] = None
    updated = await ChainPreparations.update_data(id, user.id, data)
    if not updated:
        raise _not_found()
    return updated


@router.patch('/{id}/sources/{file_id}', response_model=ChainPreparationModel)
async def update_chain_preparation_source(
    id: str,
    file_id: str,
    form_data: dict,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    confirmed = form_data.get('confirmed') if isinstance(form_data, dict) else None
    user_note = form_data.get('user_note') if isinstance(form_data, dict) else None
    try:
        data = update_source_confirmation(data, file_id, confirmed, user_note)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    updated = await ChainPreparations.update_data(id, user.id, data)
    if not updated:
        raise _not_found()
    return updated


@router.delete('/{id}/sources/{file_id}', response_model=ChainPreparationModel)
async def delete_chain_preparation_source(
    id: str,
    file_id: str,
    request: Request,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    try:
        data = remove_source(data, file_id)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    if data.get('sources'):
        try:
            data['source_review'] = await review_sources(request, user, data, preparation.mode)
        except Exception as exc:
            log.warning('Chain preparation source review failed after removal: %s', exc)
            data['source_review'] = {
                'summary': 'Сверка источников не выполнена.',
                'contradictions': [],
                'gaps': [],
                'checks': [],
                'error': str(exc),
            }
    updated = await ChainPreparations.update_data(id, user.id, data)
    if not updated:
        raise _not_found()
    return updated


@router.post('/{id}/chat', response_model=ChainPreparationModel)
async def chat_chain_preparation(
    id: str,
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    message = form_data.get('message') if isinstance(form_data, dict) else ''
    errors = validate_for_discussion(data)
    if errors:
        raise _bad_request(' '.join(errors))
    try:
        data['messages'] = await send_preparation_message(
            request, user, data, preparation.mode, str(message or '')
        )
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    data['plan'] = None
    updated = await ChainPreparations.update_data(id, user.id, data)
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
    errors = validate_for_plan(data)
    if errors:
        raise _bad_request(' '.join(errors))
    try:
        data['plan'] = await build_plan(request, user, data, preparation.mode)
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc
    updated = await ChainPreparations.update_data(id, user.id, data)
    if not updated:
        raise _not_found()
    return updated


@router.post('/{id}/approve', response_model=ChainPreparationApproveResponse)
async def approve_chain_preparation(
    id: str,
    request: Request,
    user=Depends(get_verified_user),
):
    preparation = await _get_draft(id, user)
    data = _data_copy(preparation)
    plan = data.get('plan')
    errors = validate_for_approval(data, plan)
    if errors:
        raise _bad_request(' '.join(errors))
    base_prompt = await get_base_system_prompt()
    if not base_prompt:
        raise _bad_request('Не найден базовый системный промпт цепочки.')
    try:
        section = await build_system_prompt_section(
            request, user, plan, data, preparation.mode
        )
        system_prompt = (
            base_prompt.rstrip()
            + '\n\n'
            + section.strip()
            + '\n\n'
            + build_sources_system_block(data)
        )
        chat = await create_chain_chat_from_preparation(
            user, preparation, data, system_prompt, plan
        )
    except ChainPreparationError as exc:
        raise _bad_request(str(exc)) from exc

    data['system_prompt'] = system_prompt
    data['chat_id'] = chat.id
    data['approved_at'] = int(time.time())
    updated = await ChainPreparations.update_data(
        id, user.id, data, status='approved'
    )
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

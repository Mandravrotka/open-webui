"""Read-only API инвентаря кооперационной цепочки.

Один агрегат на чат, чтобы дерево, предложения и кандидаты были из одного
снимка базы. Расчёт и пробелы не дублируются: они лежат в `state`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.models.chain import ChainResponse, get_chain
from open_webui.models.chats import Chats
from open_webui.utils.auth import get_verified_user
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


@router.get('/{id}/chain', response_model=ChainResponse | None)
async def get_chat_chain(
    id: str,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    # Доступ — ровно как у GET /api/v1/chats/{id}: проверка до SQL.
    chat = await Chats.get_accessible_chat_by_id(id, user, db=db)
    if not chat:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.NOT_FOUND)

    data = await get_chain(id, db)
    etag = f'W/"{data.meta.stamp}"'
    if request.headers.get('if-none-match') == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={'ETag': etag})

    return Response(
        content=data.model_dump_json(),
        media_type='application/json',
        headers={'ETag': etag, 'Cache-Control': 'no-store'},
    )

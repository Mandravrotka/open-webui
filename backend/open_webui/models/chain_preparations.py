"""Черновики предварительной подготовки кооперационной цепочки.

Подготовка живёт отдельно от чата: до утверждения плана чат и автомат
цепочки не создаются. Один черновик хранит форму, проверенные источники,
переписку согласования, план и сформированный системный промпт.
"""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from open_webui.internal.db import Base, get_async_db_context
from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, BigInteger, Column, Index, Text, select
from sqlalchemy.ext.asyncio import AsyncSession


class ChainPreparation(Base):
    __tablename__ = 'chain_preparation'

    id = Column(Text, primary_key=True)
    user_id = Column(Text, nullable=False)
    mode = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default='draft')
    data = Column(JSON, nullable=False)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_chain_preparation_user_status', 'user_id', 'status'),
        Index('ix_chain_preparation_updated_at', 'updated_at'),
    )


class ChainPreparationModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    mode: str
    status: str
    data: dict[str, Any]
    created_at: int
    updated_at: int


class ChainPreparationListResponse(BaseModel):
    items: list[ChainPreparationModel]
    total: int


class ChainPreparationApproveResponse(BaseModel):
    preparation: ChainPreparationModel
    chat_id: str


class ChainPreparationDiscussionResponse(BaseModel):
    preparation: ChainPreparationModel
    chat_id: str
    needs_initial_prompt: bool
    has_messages: bool


class ChainPreparationCreateForm(BaseModel):
    mode: str = 'customer'


class ChainPreparationFormUpdate(BaseModel):
    form: dict[str, Any]


class ChainPreparationSourcesAdd(BaseModel):
    file_ids: list[str]


class ChainPreparationSourceUpdate(BaseModel):
    confirmed: bool | None = None
    user_note: str | None = None


class ChainPreparationChatForm(BaseModel):
    message: str


class ChainPreparationApproveForm(BaseModel):
    plan: dict[str, Any] | None = None


def empty_preparation_data(mode: str = 'customer') -> dict[str, Any]:
    return {
        'version': 2,
        'mode': mode,
        'form': {
            'criterion': '',
            'criterion_detail': '',
            'budget_mode': '',
            'budget_rub': None,
            'deadline_mode': '',
            'deadline_days': None,
            'description': '',
            'discuss': {
                'criterion': False,
                'budget': False,
                'deadline': False,
            },
        },
        'sources': [],
        'source_review': None,
        'messages': [],
        'discussion_chat_id': None,
        'plan': None,
        'system_prompt': '',
        'chat_id': None,
    }


class ChainPreparationTable:
    async def create(
        self,
        user_id: str,
        mode: str = 'customer',
        data: dict[str, Any] | None = None,
        db: AsyncSession | None = None,
    ) -> ChainPreparationModel:
        now = int(time.time())
        payload = data if data is not None else empty_preparation_data(mode)
        async with get_async_db_context(db) as session:
            row = ChainPreparation(
                id=str(uuid4()),
                user_id=user_id,
                mode=mode,
                status='draft',
                data=payload,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return ChainPreparationModel.model_validate(row)

    async def list_by_user(
        self,
        user_id: str,
        status: str | None = 'draft',
        db: AsyncSession | None = None,
    ) -> list[ChainPreparationModel]:
        async with get_async_db_context(db) as session:
            stmt = select(ChainPreparation).where(ChainPreparation.user_id == user_id)
            if status:
                stmt = stmt.where(ChainPreparation.status == status)
            stmt = stmt.order_by(ChainPreparation.updated_at.desc())
            result = await session.execute(stmt)
            return [ChainPreparationModel.model_validate(row) for row in result.scalars().all()]

    async def get_by_id(
        self,
        id: str,
        db: AsyncSession | None = None,
    ) -> ChainPreparationModel | None:
        async with get_async_db_context(db) as session:
            row = await session.get(ChainPreparation, id)
            return ChainPreparationModel.model_validate(row) if row else None

    async def get_by_id_and_user(
        self,
        id: str,
        user_id: str,
        db: AsyncSession | None = None,
    ) -> ChainPreparationModel | None:
        async with get_async_db_context(db) as session:
            result = await session.execute(
                select(ChainPreparation).filter_by(id=id, user_id=user_id)
            )
            row = result.scalars().first()
            return ChainPreparationModel.model_validate(row) if row else None

    async def update_data(
        self,
        id: str,
        user_id: str,
        data: dict[str, Any],
        status: str | None = None,
        db: AsyncSession | None = None,
    ) -> ChainPreparationModel | None:
        async with get_async_db_context(db) as session:
            result = await session.execute(
                select(ChainPreparation).filter_by(id=id, user_id=user_id)
            )
            row = result.scalars().first()
            if not row:
                return None
            row.data = data
            if status is not None:
                row.status = status
            row.updated_at = int(time.time())
            await session.commit()
            await session.refresh(row)
            return ChainPreparationModel.model_validate(row)

    async def delete(
        self,
        id: str,
        user_id: str,
        db: AsyncSession | None = None,
    ) -> bool:
        async with get_async_db_context(db) as session:
            result = await session.execute(
                select(ChainPreparation).filter_by(id=id, user_id=user_id)
            )
            row = result.scalars().first()
            if not row:
                return False
            await session.delete(row)
            await session.commit()
            return True


ChainPreparations = ChainPreparationTable()

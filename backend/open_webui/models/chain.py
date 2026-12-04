"""Read-only доступ к таблицам кооперационной цепочки.

Таблицы `chain_*` создаёт инструмент `chain_state` (DDL внутри тула), а не
миграции Open WebUI. Поэтому здесь нет ORM-моделей: один агрегат на чат
читается сырыми SELECT'ами, а снимок фиксируется в пределах одного вызова.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

CHAIN_TABLES = ('chain_state', 'chain_node', 'chain_offer', 'chain_candidate', 'chain_part')


class ChainMeta(BaseModel):
    version: int = 0
    state_updated_at: int = 0
    data_changed_at: int = 0
    stamp: str = '0'


class ChainNode(BaseModel):
    id: str
    parent_id: str = ''
    item: str
    qty: float = 1
    unit: str = 'шт'
    kind: str = 'part'
    state: str = 'open'
    route: Any = Field(default_factory=list)
    note: str = ''
    ord: int = 0
    collapsed: bool = False
    verified: bool = False
    weight_kg: float | None = None
    updated_at: int = 0
    offers: list[dict[str, Any]] = Field(default_factory=list)
    candidates: list[dict[str, Any]] = Field(default_factory=list)


class ChainPart(BaseModel):
    name: str
    chars: int
    updated_at: int


class ChainCounts(BaseModel):
    nodes: int = 0
    open: int = 0
    buy: int = 0
    make: int = 0
    gap: int = 0
    verified: int = 0


class ChainResponse(BaseModel):
    chat_id: str
    exists: bool = False
    meta: ChainMeta = Field(default_factory=ChainMeta)
    state: dict[str, Any] | None = None
    nodes: list[ChainNode] = Field(default_factory=list)
    parts: list[ChainPart] = Field(default_factory=list)
    counts: ChainCounts = Field(default_factory=ChainCounts)


def _json(value: Any, fallback: Any) -> Any:
    if value is None or value == '':
        return fallback
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


async def _tables_present(db: AsyncSession) -> bool:
    row = (
        await db.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name='chain_state'"))
    ).first()
    return row is not None


async def get_chain(chat_id: str, db: AsyncSession) -> ChainResponse:
    """Один снимок базы на запрос. Ничего не пересчитывает и не склеивает."""
    if not await _tables_present(db):
        return ChainResponse(chat_id=chat_id)

    state_row = (
        await db.execute(
            text("SELECT state, version, updated_at FROM chain_state WHERE chat_id = :cid"),
            {'cid': chat_id},
        )
    ).first()
    if not state_row:
        return ChainResponse(chat_id=chat_id)

    state = _json(state_row[0], {})
    version = int(state_row[1] or 0)
    state_updated_at = int(state_row[2] or 0)

    node_rows = (
        await db.execute(
            text(
                'SELECT id, parent_id, item, qty, unit, kind, state, route, note, ord, '
                'collapsed, verified, weight_kg, updated_at FROM chain_node '
                'WHERE chat_id = :cid ORDER BY ord, id'
            ),
            {'cid': chat_id},
        )
    ).all()

    offer_rows = (
        await db.execute(
            text(
                'SELECT node_id, company, city, price_rub, price_unit, lead_days, terms, basis, '
                'updated_at FROM chain_offer WHERE chat_id = :cid ORDER BY company'
            ),
            {'cid': chat_id},
        )
    ).all()

    candidate_rows = (
        await db.execute(
            text(
                'SELECT node_id, operation, operation_type, candidates, note, updated_at '
                'FROM chain_candidate WHERE chat_id = :cid ORDER BY operation'
            ),
            {'cid': chat_id},
        )
    ).all()

    part_rows = (
        await db.execute(
            text('SELECT name, content, updated_at FROM chain_part WHERE chat_id = :cid ORDER BY name'),
            {'cid': chat_id},
        )
    ).all()

    offers_by_node: dict[str, list[dict[str, Any]]] = {}
    for row in offer_rows:
        offers_by_node.setdefault(row[0], []).append(
            {
                'company': row[1],
                'city': row[2] or '',
                'price_rub': row[3],
                'price_unit': row[4] or 'unit',
                'lead_days': row[5],
                'terms': row[6] or '',
                'basis': row[7] or '',
                'updated_at': int(row[8] or 0),
            }
        )

    candidates_by_node: dict[str, list[dict[str, Any]]] = {}
    for row in candidate_rows:
        candidates_by_node.setdefault(row[0], []).append(
            {
                'operation': row[1],
                'operation_type': row[2],
                'note': row[4] or '',
                'updated_at': int(row[5] or 0),
                'candidates': _json(row[3], []),
            }
        )

    nodes: list[ChainNode] = []
    counts = ChainCounts()
    for row in node_rows:
        node = ChainNode(
            id=row[0],
            parent_id=row[1] or '',
            item=row[2],
            qty=float(row[3] or 1),
            unit=row[4] or 'шт',
            kind=row[5] or 'part',
            state=row[6] or 'open',
            route=_json(row[7], []),
            note=row[8] or '',
            ord=int(row[9] or 0),
            collapsed=bool(row[10]),
            verified=bool(row[11]),
            weight_kg=float(row[12]) if row[12] is not None else None,
            updated_at=int(row[13] or 0),
            offers=offers_by_node.get(row[0], []),
            candidates=candidates_by_node.get(row[0], []),
        )
        nodes.append(node)
        counts.nodes += 1
        if node.state in ('open', 'buy', 'make', 'gap'):
            setattr(counts, node.state, getattr(counts, node.state) + 1)
        if node.verified:
            counts.verified += 1

    parts = [
        ChainPart(name=row[0], chars=len(row[1] or ''), updated_at=int(row[2] or 0))
        for row in part_rows
    ]

    stamps = [state_updated_at]
    stamps += [node.updated_at for node in nodes]
    stamps += [o['updated_at'] for group in offers_by_node.values() for o in group]
    stamps += [c['updated_at'] for group in candidates_by_node.values() for c in group]
    stamps += [part.updated_at for part in parts]
    data_changed_at = max(stamps) if stamps else 0

    return ChainResponse(
        chat_id=chat_id,
        exists=True,
        meta=ChainMeta(
            version=version,
            state_updated_at=state_updated_at,
            data_changed_at=data_changed_at,
            stamp=f'{version}-{data_changed_at}',
        ),
        state=state if isinstance(state, dict) else None,
        nodes=nodes,
        parts=parts,
        counts=counts,
    )

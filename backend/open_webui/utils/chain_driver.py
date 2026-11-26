"""Автопродолжение цепочки: сервер сам двигает ход, если шаг не закрыт.

Зачем: модель может закончить ответ посреди цепочки (после offer_save, node_mark_gap и т.п.).
Правило «работай до done» в промпте — просьба; здесь — механика.

Как включается: переменная окружения CHAIN_AUTODRIVE=1 и вызов
    await maybe_continue_chain(request, chat_id, user, model)
в конце обработки ответа (там, где сообщение уже сохранено и стрим закрыт).

Ограничения: не больше CHAIN_MAX_AUTODRIVE продолжений на один запрос пользователя,
на паузе (ask_user) и на финальном шаге не продолжает, ошибки глушатся и не ломают чат.
"""

import json
import os
from typing import Any, Optional

CHAIN_MAX_AUTODRIVE = int(os.environ.get("CHAIN_MAX_AUTODRIVE", "12"))
CHAIN_AUTODRIVE = os.environ.get("CHAIN_AUTODRIVE", "0") == "1"

PAUSE_STEPS = {"split_ask", "choose_expand", "ask_continue", "clarify_ask"}


def _read_state(chat_id: str) -> Optional[dict]:
    import sqlite3

    db = os.environ.get("DATABASE_URL", "sqlite:///./data/webui.db").replace("sqlite:///", "")
    if not db or not os.path.exists(db):
        return None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
        conn.row_factory = sqlite3.Row
        row = conn.execute("select state from chain_state where chat_id=?", (chat_id,)).fetchone()
        conn.close()
        return json.loads(row["state"]) if row else None
    except Exception:
        return None


def next_instruction(state: dict) -> Optional[str]:
    """Текст служебного сообщения, если цепочку надо продолжить. None — продолжать не нужно."""
    if not state:
        return None
    step = state.get("step") or "init"
    if step in ("done",) or step.startswith("clarify_return"):
        return None
    if step in PAUSE_STEPS:
        return None
    counter = int(state.get("autodrive_count") or 0)
    if counter >= CHAIN_MAX_AUTODRIVE:
        return None
    return (
        f"Автопродолжение: шаг «{step}» не закрыт. Вызови chain_next и выполни ровно то, что он вернул "
        f"(поле call). Не задавай вопросов вне шага-паузы. Это {counter + 1}-е продолжение из "
        f"{CHAIN_MAX_AUTODRIVE}; если данных не хватает — оформи пробел через node_mark_gap."
    )


def bump_counter(chat_id: str) -> None:
    import sqlite3

    db = os.environ.get("DATABASE_URL", "sqlite:///./data/webui.db").replace("sqlite:///", "")
    try:
        conn = sqlite3.connect(db)
        row = conn.execute("select state from chain_state where chat_id=?", (chat_id,)).fetchone()
        if not row:
            conn.close()
            return
        state = json.loads(row[0])
        state["autodrive_count"] = int(state.get("autodrive_count") or 0) + 1
        conn.execute(
            "update chain_state set state=?, version=version+1, updated_at=strftime('%s','now') where chat_id=?",
            (json.dumps(state, ensure_ascii=False), chat_id),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


async def maybe_continue_chain(request: Any, chat_id: str, user: Any, model: dict) -> bool:
    """Продолжить ход, если шаг не закрыт. Возвращает True, если продолжение запущено."""
    if not CHAIN_AUTODRIVE:
        return False
    try:
        state = _read_state(chat_id)
        text = next_instruction(state)
        if not text:
            return False
        bump_counter(chat_id)

        # служебное сообщение кладём как внутреннее: пользователь видит его как пометку, не как свой ввод
        from open_webui.models.chats import Chats
        from open_webui.models.messages import ChatMessages
        from uuid import uuid4

        message_id = str(uuid4())
        payload = {
            "id": message_id,
            "parentId": None,
            "childrenIds": [],
            "role": "user",
            "content": text,
            "model": (model or {}).get("id"),
            "meta": {"internal": True, "type": "chain_driver"},
        }
        await ChatMessages.upsert_message(
            message_id=message_id, chat_id=chat_id, user_id=getattr(user, "id", str(user)), data=payload
        )

        # запуск нового хода тем же механизмом, что и отчёты фоновых суб-агентов
        from open_webui.utils.subagents import process_pending_internal_messages

        await process_pending_internal_messages(request, chat_id, getattr(user, "id", str(user)), {"model_id": (model or {}).get("id")})
        return True
    except Exception:
        # автопродолжение не должно ломать обычный ответ
        return False
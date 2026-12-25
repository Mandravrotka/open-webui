"""
title: Chain State
description: Состояние исследовательского цикла и реестр кооперационной цепочки в базе данных инстанса (таблицы chain_state, chain_part, chain_candidate в webui.db). Кандидаты-производители по каждой операции хранятся отдельно от состояния. Доступно и модели через эти инструменты, и внешним скриптам через SQL.
version: 0.1.0
required_open_webui_version: 0.12.0
"""

import asyncio
import functools
import json
import logging
import re
import time
from typing import Optional

from pydantic import BaseModel
from sqlalchemy import text

log = logging.getLogger(__name__)

# --- Схема данных (одинакова для инструментов и для скриптов) ------------------
#
# chain_state(chat_id TEXT PRIMARY KEY, state JSON, version INTEGER, created_at INTEGER, updated_at INTEGER)
# chain_part (chat_id TEXT, name TEXT, content TEXT, updated_at INTEGER, PRIMARY KEY(chat_id, name))
#
# state = {
#   "round":        {"number": 1, "budget": 6, "goal": "...", "status": "open|closed"},
#   "mode":         "customer|participant" | None,
#   "optimization": {"param": "price|time|custom", "value": "..."},
#   "parts":        [{"name","qty","material","material_source","route_status","gaps":[]}],
#   "operations":   [{"number":"005","name":"Токарная черновая","type":"токарная",
#                     "part":"Сопло","equipment":"16К20Ф3",
#                     "requirements":{"size_mm":"Ø40×120","it":"IT10","ra":"Ra 6,3","hardness":null},
#                     "basis":{"kind":"user|gost","ref":"..."},
#                     "enterprise":"ООО «ПромКузница»","enterprise_basis":"..."}],
#     Кандидаты по операциям живут отдельно — таблица chain_candidate, инструменты
#     candidates_save / candidates_get: их много, в состояние они не помещаются.
#   "sources":      {"material": "...", "logistics": "...", "contractors": "..."},
#   "gaps":         [{"id","scope","description","blocking":true,"owner":"user|knowledge|subagent","status":"open|closed"}],
#   "assumptions":  [{"text","reason"}],
#   "decisions":    [{"round","text"}],
#   "notes":        "..."
# }

CANDIDATE_DDL = """
    CREATE TABLE IF NOT EXISTS chain_candidate (
        chat_id TEXT NOT NULL,
        node_id TEXT NOT NULL DEFAULT '',
        operation TEXT NOT NULL,
        operation_type TEXT,
        candidates JSON NOT NULL,
        note TEXT,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (chat_id, node_id, operation)
    )
    """

DDL = [
    """
    CREATE TABLE IF NOT EXISTS chain_state (
        chat_id TEXT PRIMARY KEY,
        state JSON NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chain_part (
        chat_id TEXT NOT NULL,
        name TEXT NOT NULL,
        content TEXT NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (chat_id, name)
    )
    """,
    CANDIDATE_DDL,
    """
    CREATE TABLE IF NOT EXISTS chain_node (
        chat_id TEXT NOT NULL,
        id TEXT NOT NULL,
        parent_id TEXT NOT NULL DEFAULT '',
        item TEXT NOT NULL,
        qty REAL NOT NULL DEFAULT 1,
        unit TEXT NOT NULL DEFAULT 'шт',
        kind TEXT NOT NULL DEFAULT 'part',
        state TEXT NOT NULL DEFAULT 'open',
        route JSON,
        note TEXT NOT NULL DEFAULT '',
        ord INTEGER NOT NULL DEFAULT 0,
        collapsed INTEGER NOT NULL DEFAULT 0,
        verified INTEGER NOT NULL DEFAULT 0,
        weight_kg REAL,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (chat_id, id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chain_offer (
        chat_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        company TEXT NOT NULL,
        city TEXT NOT NULL DEFAULT '',
        price_rub REAL,
        price_unit TEXT NOT NULL DEFAULT 'unit',
        lead_days REAL,
        terms TEXT NOT NULL DEFAULT '',
        basis TEXT NOT NULL DEFAULT '',
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (chat_id, node_id, company)
    )
    """,
]

LIST_KEYS = ("operations", "gaps", "assumptions", "decisions")

NODE_STATES = ("open", "buy", "make", "gap")
NODE_KINDS = ("product", "assembly", "part", "material")
CYCLE_KINDS = ("chain", "split", "expand")
CYCLE_STATUSES = ("idle", "open", "rejected", "accepted", "stopped")
CYCLE_BUDGETS = {"chain": 6, "split": 3, "expand": 3}

SCHEMA_VERSION = 2
DEFAULT_CYCLE = {
    "kind": "", "node": "", "attempt": 0, "budget": 0,
    "status": "idle", "goal": "", "gaps": [], "note": "",
}

DEFAULT_STATE = {
    "round": {"number": 0, "budget": 6, "goal": "", "status": "open"},
    "mode": None,
    "optimization": {"param": None, "value": None},
    "operations": [],
    "sources": {},
    "gaps": [],
    "assumptions": [],
    "decisions": [],
    "notes": "",
    "cycle": json.loads(json.dumps(DEFAULT_CYCLE)),
    "cycles": {},
    "ui": {"last_diagram_at": 0},
    "step": "init",
    "step_at": 0,
    "pause_since": 0,
    "answers": {},
    "budgets": {},
    "calls": [],
    "cycle_starts": {},
}


# --- автомат шагов (встроен из tools/chain_core.py) -------------------------

# --- словарь результатов ---------------------------------------------------
# «Провала» нет: пробел — такой же результат, как покупка или производство.
RESULT_BUY = "buy"          # куплено: продавец найден, есть цена и срок
RESULT_MAKE = "make"        # производим: маршрут с основаниями и входами
RESULT_GAP = "gap"          # пробел: получить негде — с причиной и источниками
RESULT_OPEN = "open"        # не раскрыто: решение «дальше не идём»
RESULT_UNKNOWN = "unknown"  # уточняется: незапланированный случай, требует функции

RESULTS = (RESULT_BUY, RESULT_MAKE, RESULT_GAP, RESULT_OPEN, RESULT_UNKNOWN)

MAX_CALL_DEPTH = 3
BACK_BUDGET = 3

# --- предикаты -------------------------------------------------------------
# Каждый предикат получает снимок и возвращает bool. Никаких обращений к сети.


def _root(snap: dict) -> dict | None:
    for node in snap.get("nodes") or []:
        if not node.get("parent"):
            return node
    return None


def _children(snap: dict, node_id: str) -> list[dict]:
    return [n for n in (snap.get("nodes") or []) if n.get("parent") == node_id]


def _verdict(snap: dict, kind: str) -> dict | None:
    """Свежий вердикт верификатора: записан после открытия цикла.

    Верификаторы пишут отчёт по узлу («вердикт-expand-Фланец»), поэтому берём самый
    поздний отчёт, имя которого начинается с «вердикт-<вид>», и проверяем, что он
    не старше открытого цикла этого вида.
    """
    prefix = f"вердикт-{kind}"
    best = None
    for name, part in (snap.get("parts") or {}).items():
        low = str(name or "").lower()
        if not low.startswith(prefix):
            continue
        at = int((part or {}).get("at") or 0)
        if best is None or at >= int(best.get("at") or 0):
            best = {'at': at, 'name': name, **(part or {})}
    if not best:
        return None
    started = int((snap.get("cycle_starts") or {}).get(kind) or 0)
    if not started:
        cycles = snap.get("cycles") or {}
        open_same = [
            int(c.get("started_at") or 0)
            for c in cycles.values()
            if c.get("kind") == kind and c.get("status") == "open"
        ]
        started = min(open_same) if open_same else 0
        if not started:
            cycle = snap.get("cycle") or {}
            if cycle.get("kind") == kind:
                started = int(cycle.get("started_at") or 0)
    if int(best.get("at") or 0) < started:
        return None
    return best


def cycle_key(kind: str, node: str) -> str:
    """Ключ цикла: у раскрытия он свой на каждый узел, у остальных видов — один."""
    return "%s:%s" % (kind or "-", node or "-")


def cycles_of(state: dict) -> dict:
    """Все циклы чата: {ключ: цикл}. Старое одиночное поле переносим на лету."""
    cycles = state.get("cycles")
    if not isinstance(cycles, dict):
        cycles = {}
        legacy = state.get("cycle") or {}
        if legacy.get("kind"):
            cycles[cycle_key(legacy.get("kind"), legacy.get("node"))] = legacy
        state["cycles"] = cycles
    return cycles


def open_cycles(state: dict, kind: str = "") -> list:
    """Открытые циклы (можно с фильтром по виду): раскрытие идёт параллельно по узлам."""
    items = [c for c in cycles_of(state).values() if c.get("status") == "open"]
    return [c for c in items if not kind or c.get("kind") == kind]


def cycle_for(state: dict, kind: str, node: str) -> dict:
    return cycles_of(state).get(cycle_key(kind, node)) or {}


def _cycle_target(state: dict, node: str = "") -> dict:
    """Цикл, который закрывают: по узлу, иначе последний открытый, иначе последний тронутый."""
    node = (node or "").strip()
    cycles = cycles_of(state)
    if node:
        for cycle in cycles.values():
            if str(cycle.get("node") or "") == node and cycle.get("kind") == "expand":
                return cycle
        # модель могла передать узел для структурного цикла: он один, узел у него тоже есть
        for cycle in cycles.values():
            if cycle.get("kind") in ("split", "chain") and cycle.get("status") == "open":
                return cycle
        return {}
    opens = open_cycles(state)
    if opens:
        # несколько раскрытий открыто — закрываем то, у которого есть свежий вердикт
        return opens[-1]
    return state.get("cycle") or {}


def _split_questions(questions: list) -> list:
    """Разбить вопрос с более чем тремя вариантами на несколько вопросов.

    Платформенная карточка допускает 2-3 варианта на вопрос. Модель часто присылает
    «выбери узлы» одной карточкой на семь вариантов — она не создаётся, и модель
    сваливается на встроенный ask_user. Режем сами.
    """
    out = []
    for q in questions or []:
        if not isinstance(q, dict):
            continue
        options = q.get("options") or []
        if len(options) > 3:
            chunks = [options[i:i + 3] for i in range(0, len(options), 3)]
            for idx, chunk in enumerate(chunks, 1):
                out.append(
                    {
                        **q,
                        "id": "%s_%d" % (q.get("id") or "q", idx),
                        "header": ("%s (%d/%d)" % (q.get("header") or "", idx, len(chunks)))[:48],
                        "options": chunk,
                    }
                )
        else:
            out.append(q)
    return out[:6]


def p_root_exists(snap: dict) -> bool:
    return _root(snap) is not None


def p_diagram_after_tree(snap: dict) -> bool:
    """Первый экран: схема показана после того, как дерево заведено."""
    tree_at = int(snap.get("tree_at") or 0)
    return tree_at > 0 and int(snap.get("diagram_at") or 0) >= tree_at


def p_root_decided(snap: dict) -> bool:
    """У корня есть предложение либо объявленный пробел с причиной."""
    root = _root(snap)
    if root is None:
        return False
    if root.get("offers"):
        return True
    if root.get("state") == RESULT_GAP and (root.get("note") or "").strip():
        return True
    return root.get("state") in (RESULT_MAKE, RESULT_BUY)


def p_split_answer(snap: dict) -> bool:
    return bool((snap.get("answers") or {}).get("split"))


def p_children_ge_2(snap: dict) -> bool:
    """Состав записан: детей не меньше, чем обещано в ответе пользователя (минимум два)."""
    root = _root(snap)
    if not root:
        return False
    expected = int(snap.get("expected_children") or 0)
    need = max(2, expected)
    return len(_children(snap, root["id"])) >= need


def p_split_verdict(snap: dict) -> bool:
    verdict = _verdict(snap, "split")
    return bool(verdict and verdict.get("ok"))


def p_expand_answer(snap: dict) -> bool:
    return bool((snap.get("answers") or {}).get("expand"))


def _node_closed(node: dict) -> bool:
    if node.get("has_children"):
        # узел собирается из состава: его стоимость и срок несут дети
        return True
    state = node.get("state")
    if state == RESULT_BUY:
        return bool(node.get("offers"))
    if state == RESULT_MAKE:
        return bool(node.get("route_ops")) and bool(node.get("route_with_basis")) and bool(node.get("verified"))
    if state == RESULT_GAP:
        return bool((node.get("note") or "").strip())
    if state == RESULT_OPEN:
        return True
    return False


def p_expand_ready(snap: dict) -> bool:
    """Выбранные пользователем узлы получили решение: куплено, производим или пробел.
    «Не раскрыто» решением не считается, если узел выбран для раскрытия.
    Открытый цикл раскрытия держит шаг: пока узел не принят верификатором, работа не закончена."""
    if [c for c in (snap.get("cycles") or {}).values()
            if c.get("kind") == "expand" and c.get("status") == "open"]:
        return False
    chosen = list(snap.get("chosen") or [])
    for node in snap.get("nodes") or []:
        if node.get("parent") is None or node.get("kind") == "material":
            continue
        if chosen and node.get("id") not in chosen:
            continue
        if node.get("has_children"):
            continue
        state = node.get("state")
        if state == RESULT_BUY and node.get("offers"):
            continue
        if state == RESULT_MAKE and node.get("route_ops"):
            continue
        if state == RESULT_GAP and (node.get("note") or "").strip():
            continue
        return False
    return True


def p_expand_ready_checks(snap: dict) -> bool:
    """Раскрытие готово к проверке: у каждого выбранного узла есть маршрут с основанием,
    предложение или объявленный пробел. Вердикт проверяется следующим шагом."""
    if [c for c in (snap.get("cycles") or {}).values()
            if c.get("kind") == "expand" and c.get("status") == "open"]:
        return False
    chosen = set((snap.get("answers") or {}).get("expand") or [])
    for node in snap.get("nodes") or []:
        if node.get("parent") is None or node.get("kind") == "material":
            continue
        if chosen and node["id"] not in chosen:
            continue
        state = node.get("state")
        if state == RESULT_BUY and node.get("offers"):
            continue
        if state == RESULT_MAKE and node.get("route_ops") and node.get("route_with_basis"):
            continue
        if state == RESULT_GAP and (node.get("note") or "").strip():
            continue
        if state == RESULT_OPEN:
            # выбранный узел ещё не раскрыт: шаг держится, пока он не получит результат
            return False
        return False
    return True


def p_all_decided(snap: dict) -> bool:
    """Каждый узел закрыт результатом — включая входы-материалы.

    Раньше материалы и «невыбранные» узлы пропускались, и цепочка уходила в расчёт
    с открытыми листами АБС: модель потом пыталась решить их на шаге расчёта, где
    node_set запрещён, и просила разрешения вместо работы.
    """
    for node in snap.get("nodes") or []:
        if node.get("parent") is None:
            continue
        state = node.get("state")
        if state in (RESULT_UNKNOWN, RESULT_OPEN):
            return False
        if not _node_closed(node):
            return False
    return True


def _expand_verdict_for(snap: dict, cycle: dict) -> dict | None:
    """Свежий вердикт раскрытия именно по узлу этого цикла: чужой узел его не закрывает."""
    node_ref = str((cycle or {}).get("node") or "")
    started = int((cycle or {}).get("started_at") or 0)
    if not started:
        started = int((snap.get("cycle_starts") or {}).get("expand") or 0)
    nodes = snap.get("nodes") or []
    own = next((n for n in nodes if str(n.get("id")) == node_ref), None) if node_ref else None
    own_item = str((own or {}).get("item") or "").lower()
    others = [
        str(n.get("item") or "").lower()
        for n in nodes
        if n.get("parent") and str(n.get("id")) != node_ref and str(n.get("item") or "").strip()
    ]
    best = None
    for name, part in (snap.get("parts") or {}).items():
        low = str(name or "").lower()
        if not low.startswith("вердикт-expand"):
            continue
        at = int((part or {}).get("at") or 0)
        if at < started:
            continue
        own_named = bool(node_ref and node_ref.lower() in low) or bool(own_item and own_item in low)
        if not own_named and any(o and o in low for o in others):
            continue  # отчёт о другом узле
        if best is None or at >= int(best.get("at") or 0):
            best = {"at": at, "name": name, **(part or {})}
    return best


def p_expand_verdict(snap: dict) -> bool:
    cycles = [
        c
        for c in (snap.get("cycles") or {}).values()
        if c.get("kind") == "expand" and c.get("status") in ("open", "accepted")
    ]
    legacy = snap.get("cycle") or {}
    if not cycles and legacy.get("kind") == "expand" and legacy.get("status") in ("open", "accepted"):
        cycles = [legacy]
    if cycles:
        for cycle in cycles:
            verdict = _expand_verdict_for(snap, cycle)
            if verdict and verdict.get("ok"):
                return True
        return False
    verdict = _verdict(snap, "expand")
    return bool(verdict and verdict.get("ok"))


def p_calc_fresh(snap: dict) -> bool:
    calc_at = int(snap.get("calc_at") or 0)
    changed = int(snap.get("data_changed_at") or 0)
    return calc_at > 0 and calc_at >= changed


def p_diagram_fresh(snap: dict) -> bool:
    return int(snap.get("diagram_at") or 0) >= int(snap.get("calc_at") or 0) > 0


def p_continue_stop(snap: dict) -> bool:
    answer = (snap.get("answers") or {}).get("continue")
    text = answer if isinstance(answer, str) else str((answer or {}).get("value") or "")
    return text.strip().lower() in ("stop", "хватит", "достаточно", "нет")


def p_continue_answer(snap: dict) -> bool:
    answers = snap.get("answers") or {}
    return "continue" in answers


# --- таблица шагов ---------------------------------------------------------
# allow   — инструменты, разрешённые на шаге
# advance — переходы вперёд: (предикат, следующий шаг)
# back    — возвраты назад: (предикат, шаг, бюджет) — так объявляется цикл
# call    — вызов функции уточнения: (предикат, функция)
# pause   — шаг ждёт человека, другого хода нет
# Один источник правды: если инструмента нет в allow, инструкция шага его не велит.
# clarify_ask спрашивает; evidence/apply/return — проверяют, пишут и возвращают.
# split_ask — только вопрос; состав пишется на split_build после ответа.

STEPS: dict[str, dict] = {
    "init": {
        "title": "Разбор документации",
        "allow": ["state_init", "cad_analyzer", "nodes_init"],
        "advance": [("root_exists", "root_diagram")],
        "call": [("unplanned_gap", "clarify")],
    },
    "root_diagram": {
        "title": "Первый экран: схема изделия",
        "allow": ["generate_chain_diagram", "cad_analyzer"],
        "advance": [("diagram_after_tree", "root_offer")],
    },
    "root_offer": {
        "title": "Можно ли получить изделие целиком",
        # состав можно готовить заранее: отказ на node_add — самая частая причина застревания
        "allow": ["offer_save", "node_mark_gap", "node_set", "node_add"],
        "advance": [("root_decided", "split_ask")],
        "call": [("unplanned_gap", "clarify")],
    },
    "split_ask": {
        "title": "Вопрос: как разбиваем изделие",
        # состав пишется на split_build после ответа; на паузе только вопрос
        "allow": [],
        "advance": [("split_answer", "split_build")],
        "pause": True,
    },
    "split_build": {
        "title": "Запись состава",
        "allow": ["node_add", "node_remove", "cycle_start"],
        "advance": [("children_ge_2", "split_verify")],
        "call": [("unplanned_gap", "clarify")],
    },
    "split_verify": {
        "title": "Проверка разбиения верификатором",
        "allow": ["cycle_start", "cycle_accept", "cycle_reject", "node_add", "part_save", "delegate_task"],
        "advance": [("split_verdict", "choose_expand")],
        # пустой или урезанный состав нечего проверять: возвращаемся к записи состава,
        # иначе шаг висит на проверке и цепочка объявляет тупик
        "back": [("children_lt_2", "split_build", 99), ("split_rejected", "split_build", 5)],
        "call": [("unplanned_gap", "clarify")],
    },
    "choose_expand": {
        "title": "Вопрос: какие узлы раскрываем",
        # шаг мог открыться раньше, чем модель приняла вердикт разбиения:
        # даём закрыть висящий цикл, иначе он остаётся непроверенным навсегда
        "allow": ["cycle_accept", "cycle_reject"],
        "advance": [("expand_answer", "expand_build")],
        "pause": True,
    },
    "expand_build": {
        "title": "Раскрытие узлов в производство",
        # cycle_accept/cycle_reject — закрыть текущий цикл можно всегда, иначе модель
        # попадает в тупик: следующий узел не открыть, текущий не закрыть.
        # offer_save — покупные заготовки модель документирует по ходу раскрытия.
        "allow": ["node_add", "node_set", "candidates_save", "node_remove", "cycle_start", "cycle_accept", "cycle_reject",
                  "offer_save", "chain_ask", "part_save", "delegate_task"],
        "advance": [("expand_ready", "expand_verify")],
        "call": [("unplanned_gap", "clarify")],
    },
    "expand_verify": {
        "title": "Проверка раскрытия верификатором",
        "allow": ["cycle_accept", "cycle_reject", "offer_save", "node_set", "candidates_save", "chain_ask", "part_save", "delegate_task"],
        "advance": [("expand_verdict", "offers")],
        "back": [("expand_rejected", "expand_build", BACK_BUDGET)],
        "call": [("unplanned_gap", "clarify")],
    },
    "offers": {
        "title": "Предложения по узлам",
        "allow": ["offer_save", "node_mark_gap"],
        "advance": [("all_decided", "calc")],
        "call": [("unplanned_gap", "clarify")],
    },
    "calc": {
        "title": "Расчёт цены, срока и километров",
        "allow": ["chain_calc"],
        "advance": [("calc_fresh", "diagram")],
    },
    "diagram": {
        "title": "Показ схемы",
        "allow": ["generate_chain_diagram"],
        "advance": [("diagram_fresh", "ask_continue")],
    },
    "ask_continue": {
        "title": "Вопрос: раскрываем дальше",
        "allow": [],
        "advance": [("continue_stop", "done"), ("continue_answer", "expand_build")],
        "pause": True,
    },
    "done": {
        "title": "Цепочка закрыта",
        "allow": [],
        "advance": [],
        "final": True,
    },
    # --- функция уточнения: вызов с возвратом ---
    "clarify_ask": {
        "title": "Уточнение: вопрос пользователю",
        "allow": [],
        "advance": [("clarify_answer", "clarify_evidence")],
        "pause": True,
    },
    "clarify_evidence": {
        "title": "Уточнение: проверка по ГОСТам и базе",
        "allow": ["sandbox_grep", "part_save", "delegate_task"],
        "advance": [("clarify_evidence_done", "clarify_apply")],
    },
    "clarify_apply": {
        "title": "Уточнение: запись решения",
        "allow": ["node_set", "offer_save", "node_add", "node_mark_gap"],
        "advance": [("clarify_applied", "clarify_return")],
    },
    "clarify_return": {
        "title": "Уточнение: возврат в вызвавший шаг",
        "allow": [],
        "advance": [("clarify_returned", "__return__")],
    },
}

PREDICATES = {
    "root_exists": p_root_exists,
    "root_decided": p_root_decided,
    "diagram_after_tree": p_diagram_after_tree,
    "split_answer": p_split_answer,
    "children_ge_2": p_children_ge_2,
    "children_lt_2": lambda s: not p_children_ge_2(s),
    "split_verdict": p_split_verdict,
    "expand_answer": p_expand_answer,
    "all_decided": p_all_decided,
    "expand_verdict": p_expand_verdict,
    "calc_fresh": p_calc_fresh,
    "diagram_fresh": p_diagram_fresh,
    "continue_answer": p_continue_answer,
    "continue_stop": p_continue_stop,
    "expand_ready": p_expand_ready,
    # вердикты-отказы и события функции уточнения считаются по флагам снимка
    "split_rejected": lambda s: bool((_verdict(s, "split") or {}).get("rejected")),
    "expand_rejected": lambda s: bool((_verdict(s, "expand") or {}).get("rejected")),
    "unplanned_gap": lambda s: bool(s.get("unplanned")),
    "clarify_answer": lambda s: bool((s.get("answers") or {}).get("clarify")),
    "clarify_evidence_done": lambda s: bool(s.get("clarify_evidence")),
    "clarify_applied": lambda s: bool(s.get("clarify_applied")),
    "clarify_returned": lambda s: bool(s.get("clarify_returned")),
}

STEP_ORDER = [s for s in STEPS if not s.startswith("clarify_")]

# chain_next только читает состояние — он разрешён на любом шаге.
# chain_ask — обёртка над ask_user: задаёт вопрос и сразу двигает шаг, поэтому
# разрешён ровно на паузах.
for _step_name, _step_body in STEPS.items():
    _allow = _step_body.get("allow")
    if _step_body.get("final"):
        continue
    if isinstance(_allow, list) and "chain_next" not in _allow:
        _allow.append("chain_next")
    if isinstance(_allow, list) and _step_body.get("pause") and "chain_ask" not in _allow:
        _allow.append("chain_ask")
    if isinstance(_allow, list) and "delegate_task" in _allow and "chain_fanout" not in _allow:
        _allow.append("chain_fanout")


# --- работа автомата -------------------------------------------------------


def current_step(snap: dict) -> str:
    """Текущий шаг — курсор состояния. Его двигает только автомат, не модель."""
    step = snap.get("step") or "init"
    return step if step in STEPS else "init"


def allowed_tools(snap: dict) -> list[str]:
    return list(STEPS.get(current_step(snap), {}).get("allow") or [])


def is_allowed(snap: dict, tool: str) -> bool:
    return tool in allowed_tools(snap)


def next_action(snap: dict) -> dict:
    """Что делать дальше: для гейта в инструментах и для шлюза хода."""
    step_name = current_step(snap)
    step = STEPS[step_name]
    if step.get("final"):
        return {"step": step_name, "done": True}
    if step.get("pause"):
        return {"step": step_name, "pause": True, "why": f"нужен ответ пользователя: {step['title']}"}
    return {
        "step": step_name,
        "done": False,
        "allow": list(step.get("allow") or []),
        "why": step["title"],
    }


def transition(snap: dict) -> dict:
    """Один законный переход из текущего шага — или blocked с тем, что разрешено."""
    step_name = current_step(snap)
    step = STEPS.get(step_name, {})
    if step.get("final"):
        return {"from": step_name, "to": step_name, "kind": "final"}

    for pred, target in step.get("advance") or []:
        if PREDICATES[pred](snap):
            return {"from": step_name, "to": target, "kind": "advance", "by": pred}

    for pred, target, budget in step.get("back") or []:
        if PREDICATES[pred](snap):
            used = int((snap.get("budgets") or {}).get(f"{step_name}:{target}") or 0)
            if used < budget:
                return {
                    "from": step_name,
                    "to": target,
                    "kind": "back",
                    "by": pred,
                    "attempt": used + 1,
                    "budget": budget,
                }
            return {"from": step_name, "to": target, "kind": "back_exhausted", "by": pred, "budget": budget}

    for pred, function in step.get("call") or []:
        if PREDICATES[pred](snap):
            if len(snap.get("calls") or []) >= MAX_CALL_DEPTH:
                return {"from": step_name, "kind": "call_refused", "why": "стек уточнений глубже трёх"}
            return {"from": step_name, "to": function, "kind": "call", "by": pred}

    return {"from": step_name, "kind": "blocked", "allow": list(step.get("allow") or [])}


def tick(snap: dict, limit: int = 50) -> list[dict]:
    """Двинуть курсор по всем переходам, которые уже законны.

    Вызывается после каждого изменения данных. Модель шаг не двигает — она только
    меняет данные, а курсор следует за предикатами.
    """
    moves: list[dict] = []
    for _ in range(limit):
        step_name = current_step(snap)
        step = STEPS.get(step_name, {})
        if step.get("final"):
            break

        move = transition(snap)
        kind = move.get("kind")

        if kind == "advance":
            target = move["to"]
            if target == "__return__":
                popped = pop_call(snap)
                snap["step"] = popped.get("return_to") or "done"
            else:
                snap["step"] = target
            moves.append(move)
            continue

        if kind == "back":
            key = f"{step_name}:{move['to']}"
            budgets = dict(snap.get("budgets") or {})
            budgets[key] = int(move["attempt"])
            snap["budgets"] = budgets
            snap["step"] = move["to"]
            moves.append(move)
            continue

        if kind == "call":
            pushed = push_call(snap, step_name, (snap.get("unplanned") or {}).get("subject", ""),
                               (snap.get("unplanned") or {}).get("reason", ""))
            if pushed.get("error"):
                moves.append({**move, "kind": "call_refused", "why": pushed["error"]})
                break
            snap["step"] = "clarify_ask"
            moves.append({**move, "depth": pushed.get("depth")})
            continue

        if kind in ("back_exhausted", "call_refused"):
            moves.append(move)
            break

        break
    return moves


def _pick_nodes(text: str, nodes: list) -> list:
    """Какие узлы пользователь выбрал для раскрытия.

    Опции карточки могут называть не детали, а группы («все четыре полимерные»),
    поэтому кроме совпадения по названию понимаем слова «все/обе/оба».
    """
    low = str(text or "").lower()
    picked = [n["id"] for n in nodes if n.get("parent") and str(n.get("item") or "").lower() in low]
    if picked:
        return picked
    if re.search(r"(^|[^а-яё])(все|всех|обе|оба|всё)([^а-яё]|$)", low):
        return [n["id"] for n in nodes if n.get("parent")]
    return []


def apply_answer(snap: dict, key: str, value) -> dict:
    """Записать ответ пользователя. Для «продолжаем» курсор переставляется явно:
    остановка закрывает цепочку, согласие открывает новый круг раскрытия."""
    answers = dict(snap.get("answers") or {})
    answers[key] = value
    snap["answers"] = answers
    if key == "continue":
        text = value if isinstance(value, str) else str((value or {}).get("value") or "")
        stop = text.strip().lower() in ("stop", "хватит", "достаточно", "нет")
        snap["step"] = "done" if stop else "expand_build"
        snap["budgets"] = {
            k: v for k, v in (snap.get("budgets") or {}).items() if not k.startswith("expand")
        }
    return {"ok": True, "step": snap.get("step")}


def push_call(snap: dict, return_to: str, subject: str, reason: str = "") -> dict:
    """Положить кадр на стек уточнений. Глубже трёх — отказ, случай становится пробелом."""
    stack = list(snap.get("calls") or [])
    if len(stack) >= MAX_CALL_DEPTH:
        return {
            "error": "стек уточнений глубже трёх",
            "hint": "запиши случай как объявленный результат «пробел: нет данных» и иди дальше",
        }
    stack.append({"return_to": return_to, "subject": subject, "reason": reason, "attempt": 1})
    snap["calls"] = stack
    snap["clarify_stage"] = None
    return {"ok": True, "depth": len(stack), "return_to": return_to}


def pop_call(snap: dict) -> dict:
    """Снять кадр: управление возвращается в тот шаг, откуда вызвали."""
    stack = list(snap.get("calls") or [])
    if not stack:
        return {"error": "стек уточнений пуст"}
    frame = stack.pop()
    snap["calls"] = stack
    snap["clarify_stage"] = None
    return {"ok": True, "return_to": frame.get("return_to")}


def walk_report() -> dict:
    """Обход таблицы: у каждого шага есть ход, нет тупиков, финал достижим."""
    problems = []
    for name, step in STEPS.items():
        if step.get("final"):
            continue
        moves = (
            len(step.get("advance") or [])
            + len(step.get("back") or [])
            + len(step.get("call") or [])
            + (1 if step.get("pause") else 0)
        )
        if moves == 0:
            problems.append(f"шаг {name}: нет ни одного перехода — тупик")
        for pred, _ in step.get("advance") or []:
            if pred not in PREDICATES:
                problems.append(f"шаг {name}: предикат {pred} не объявлен")
        for pred, _target, budget in step.get("back") or []:
            if pred not in PREDICATES:
                problems.append(f"шаг {name}: предикат {pred} не объявлен")
            if int(budget) <= 0:
                problems.append(f"шаг {name}: бюджет возврата не положителен")
        for pred, _fn in step.get("call") or []:
            if pred not in PREDICATES:
                problems.append(f"шаг {name}: предикат {pred} не объявлен")
    # достижимость: из init должен быть путь до каждого шага
    edges = {}
    for name, step in STEPS.items():
        targets = [t for _, t in (step.get("advance") or []) if t != "__return__"]
        targets += [t for _, t, _b in (step.get("back") or [])]
        targets += ["clarify_ask" if t == "clarify" else t for _, t in (step.get("call") or [])]
        edges[name] = [t for t in targets if t in STEPS]

    seen = {"init"}
    queue = ["init"]
    while queue:
        cur = queue.pop(0)
        for nxt in edges.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    unreachable = [name for name in STEPS if name not in seen]
    if unreachable:
        problems.append("недостижимые шаги: " + ", ".join(unreachable))

    return {"steps": len(STEPS), "order": STEP_ORDER, "problems": problems, "reachable": len(seen)}
def _now() -> int:
    return int(time.time())


def _json(value, default):
    if value in (None, "", "null"):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def _merge(target: dict, patch: dict) -> dict:
    """Поверхностное слияние по ключам; списки заменяются целиком, словари сливаются."""
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            target[key] = {**target[key], **value}
        else:
            target[key] = value
    return target


def _qty(value) -> float:
    try:
        return float(str(value).replace(",", "."))
    except Exception:
        return 1.0


def _norm_gaps(gaps) -> list:
    """Пробелы цикла — структурой, чтобы следующая попытка знала, что именно чинить."""
    data = _json(gaps, None)
    if isinstance(data, str):
        data = [data]
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if isinstance(item, str):
            txt = item.strip()
            if txt:
                out.append({"code": "", "text": txt, "node": ""})
        elif isinstance(item, dict):
            txt = str(item.get("text") or item.get("description") or "").strip()
            if txt:
                out.append(
                    {
                        "code": str(item.get("code") or "").strip(),
                        "text": txt,
                        "node": str(item.get("node") or "").strip(),
                    }
                )
    return out


def _tree_rows(rows) -> list:
    """Строки chain_node → дерево: дети, порядок, пути от корня."""
    nodes = {}
    for r in rows:
        nid = str(r.get("id") or "").strip()
        if not nid:
            continue
        route = _json(r.get("route"), [])
        nodes[nid] = {
            "id": nid,
            "parent": str(r.get("parent_id") or "").strip(),
            "item": str(r.get("item") or "").strip(),
            "qty": _qty(r.get("qty")),
            "unit": str(r.get("unit") or "шт").strip(),
            "kind": str(r.get("kind") or "part").strip(),
            "state": str(r.get("state") or "open").strip(),
            "route": route if isinstance(route, list) else [],
            "note": str(r.get("note") or "").strip(),
            "ord": int(r.get("ord") or 0),
            "collapsed": bool(r.get("collapsed")),
            "verified": bool(r.get("verified")),
            "weight_kg": _qty(r.get("weight_kg")) if r.get("weight_kg") is not None else None,
            "offers": [],
            "children": [],
            "path": "",
            "depth": 0,
            "updated_at": int(r.get("updated_at") or 0),
        }
    roots = []
    for n in nodes.values():
        parent = nodes.get(n["parent"])
        if parent is None:
            roots.append(n)
        else:
            parent["children"].append(n)
    for n in nodes.values():
        n["children"].sort(key=lambda c: (c["ord"], c["item"]))

    def walk(node, prefix, depth):
        node["path"] = prefix + node["item"]
        node["depth"] = depth
        for child in node["children"]:
            walk(child, node["path"] + " / ", depth + 1)

    roots.sort(key=lambda c: (c["ord"], c["item"]))
    for r in roots:
        walk(r, "", 0)
    return roots


def _tree_flat(roots) -> list:
    out = []

    def walk(node):
        out.append(
            {
                "id": node["id"],
                "item": node["item"],
                "qty": node["qty"],
                "unit": node["unit"],
                "kind": node["kind"],
                "state": node["state"],
                "note": node["note"],
                "path": node["path"],
                "depth": node["depth"],
                "collapsed": node["collapsed"],
                "verified": node["verified"],
                "weight_kg": node["weight_kg"],
                "ops": len(node["route"]),
                "offers": len(node["offers"]),
                "updated_at": node.get("updated_at", 0),
            }
        )
        for child in node["children"]:
            walk(child)

    for r in roots:
        walk(r)
    return out


def _tree_counts(flat) -> dict:
    counts = {"total": len(flat), "by_state": {}, "with_offers": 0}
    for n in flat:
        counts["by_state"][n["state"]] = counts["by_state"].get(n["state"], 0) + 1
        if n["offers"]:
            counts["with_offers"] += 1
    return counts


def _plural(n, one: str, few: str, many: str) -> str:
    count = abs(int(n or 0))
    if count % 10 == 1 and count % 100 != 11:
        return f"{count} {one}"
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return f"{count} {few}"
    return f"{count} {many}"


def _tree_text(roots) -> str:
    lines = []

    def count_descendants(node) -> int:
        return sum(1 + count_descendants(child) for child in node["children"])

    def walk(node, indent):
        extra = ""
        if node["state"] == "make":
            extra += f" · операций: {len(node['route'])}"
        if node["offers"]:
            extra += f" · предложений: {len(node['offers'])}"
        if node["state"] == "make" and not node["verified"]:
            extra += " · НЕ ПРОВЕРЕНО"
        if node["weight_kg"]:
            extra += f" · {node['weight_kg']:g} кг"
        if node["collapsed"]:
            extra += f" · свёрнуто: {_plural(count_descendants(node), 'узел', 'узла', 'узлов')} внутри"
        lines.append(f"{indent}{node['item']} ×{node['qty']:g} — {node['state']}{extra}")
        if node["collapsed"]:
            return
        for child in node["children"]:
            walk(child, indent + "  ")

    for r in roots:
        walk(r, "")
    return "\n".join(lines)



def _num_or_none(value):
    """Число из значения или None, если значения нет."""
    if value is None:
        return None
    text = str(value).strip().replace(" ", "").replace(",", ".")
    if text in ("", "None", "null", "-", "—"):
        return None
    try:
        return float(text)
    except Exception:
        return None


_NUM_IN_TEXT = re.compile(r"(\d+(?:[.,]\d+)?)")


def _num_from_text(value):
    """Первое число из значения: «380 ₽/шт при партии 100» → 380, «3–5 дней» → 3.

    Нужно потому, что модель пишет цены и сроки текстом, а расчёт ждёт число.
    Диапазон трактуется по нижней границе, «от 900 ₽/час» — как 900 (ставка, не цена).
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(" ", " ").strip()
    if not text or text.lower() in ("none", "null", "-", "—"):
        return None
    direct = _num_or_none(text)
    if direct is not None:
        return direct
    match = _NUM_IN_TEXT.search(text)
    return float(match.group(1).replace(",", ".")) if match else None


def _is_rate_text(value) -> bool:
    """«1 250 ₽/час» — это ставка, а не цена операции."""
    text = str(value or "").lower().replace(" ", " ")
    return ("₽/час" in text) or ("₽/ч" in text) or ("руб/час" in text) or ("руб/ч" in text)


def _round2(value):
    return None if value is None else round(float(value), 2)


def _pick_offer(offers, criterion: str):
    """Лучшее предложение по узлу: по сроку или по цене (по умолчанию — цена)."""
    priced = [o for o in offers if _num_from_text(o.get("price_rub")) is not None]
    if not priced:
        return None
    if criterion == "time":
        timed = [o for o in priced if _num_or_none(o.get("lead_days")) is not None]
        if timed:
            return min(timed, key=lambda o: (_num_or_none(o.get("lead_days")), _num_or_none(o.get("price_rub"))))
    return min(priced, key=lambda o: (_num_or_none(o.get("price_rub")), _num_or_none(o.get("lead_days")) or 10**9))


def _best_candidate(cands, criterion: str):
    """Лучший кандидат на операцию: по сроку или по цене."""
    usable = [c for c in (cands or []) if isinstance(c, dict)]
    if not usable:
        return None

    def key(c):
        cost = _num_or_none(c.get("cost_rub"))
        days = _num_or_none(c.get("time_days"))
        if criterion == "time":
            return (days if days is not None else 10 ** 9, cost if cost is not None else 10 ** 12)
        return (cost if cost is not None else 10 ** 12, days if days is not None else 10 ** 9)

    return min(usable, key=key)



def _eval_candidate(cand):
    """Оценка кандидата без изменения входа: цена и срок из cost_rub или ставка × часы."""
    if not isinstance(cand, dict):
        return None
    cost = _num_or_none(cand.get("cost_rub"))
    rate = _num_or_none(cand.get("rate_rub_hour"))
    hours = _num_or_none(cand.get("hours_est"))
    raw = cand.get("cost_rub")
    if cost is None and raw not in (None, ""):
        parsed = _num_from_text(raw)
        if parsed is not None:
            if _is_rate_text(raw):
                rate = rate if rate is not None else parsed
            else:
                cost = parsed
    if cost is None and rate is not None and hours is not None:
        cost = round(rate * hours, 2)
    days = _num_or_none(cand.get("time_days"))
    if days is None:
        days = _num_from_text(cand.get("time_days"))
    return {"cost_rub": _round2(cost), "time_days": days}



def _eval_transport(cand, km, weight, qty):
    """Оценка перевозки: cost_rub — сумма за рейс; иначе тариф × километры/массу/часы/штуки."""
    if not isinstance(cand, dict):
        return None
    cost = _num_or_none(cand.get("cost_rub"))
    rate = _num_or_none(cand.get("rate_rub"))
    if rate is None:
        rate = _num_or_none(cand.get("rate_rub_hour"))
    unit = str(cand.get("price_unit") or "trip").strip().lower()
    if cost is None and rate is not None:
        if unit == "km" and km is not None:
            cost = rate * km
        elif unit == "km_kg" and km is not None and weight:
            cost = rate * km * weight
        elif unit == "kg" and weight:
            cost = rate * weight
        elif unit == "hour":
            hours = _num_or_none(cand.get("hours_est"))
            cost = rate * hours if hours is not None else None
        elif unit == "unit":
            cost = rate * float(qty or 1)
        else:
            cost = rate
    days = _num_or_none(cand.get("time_days"))
    if days is None:
        days = _num_from_text(cand.get("time_days"))
    return {"cost_rub": _round2(cost), "time_days": days, "km": _round2(km), "price_unit": unit}


def _calc_tree(roots, criterion: str = "price", candidates: dict = None):
    """Расчёт дерева: цена снизу вверх, срок критическим путём, сравнение «купить / произвести».

    Цена операции берётся из маршрута, а если её там нет — из выбранного кандидата.
    """
    candidates = candidates or {}
    records: dict = {}

    def walk(node):
        for child in node["children"]:
            walk(child)

        ops = node["route"] or []
        node_cands = candidates.get(node["id"]) or {}
        chosen = []
        op_alts = []
        for op in ops:
            name = str(op.get("name") or "").strip()
            op_type = str(op.get("type") or "").strip()
            cands = node_cands.get(name) or node_cands.get(op_type) or []
            if not cands:
                # ключ мог быть записан с уточнением: «токарная-1», «токарная (черновая)»
                for key, value in node_cands.items():
                    if not key:
                        continue
                    key_low, name_low = key.lower(), name.lower()
                    if name_low.startswith(key_low) or (op_type and key_low.startswith(op_type.lower())):
                        cands = value
                        break
            is_transport = str(op.get("type") or "").strip().lower() == "transport" or bool(
                str(op.get("from_city") or "").strip() or str(op.get("to_city") or "").strip()
            )
            from_city = str(op.get("from_city") or "").strip()
            to_city = str(op.get("to_city") or "").strip()
            km = None
            if is_transport and from_city and to_city:
                c_from, c_to = _coords(from_city), _coords(to_city)
                if c_from and c_to:
                    km = _haversine_km(c_from, c_to)
                elif from_city.lower() == to_city.lower():
                    km = 0.0
            weight = _num_or_none(node.get("weight_kg"))
            qty = float(node.get("qty") or 1)
            evaluated = []
            for raw in cands:
                ev = _eval_transport(raw, km, weight, qty) if is_transport else _eval_candidate(raw)
                if ev is None:
                    continue
                evaluated.append({**raw, **ev})
            valid = [c for c in evaluated if c.get("limits_ok") is not False]
            if valid:
                if criterion == "time":
                    best = min(valid, key=lambda c: (
                        c["time_days"] if c["time_days"] is not None else 10 ** 9,
                        c["cost_rub"] if c["cost_rub"] is not None else 10 ** 12,
                    ))
                else:
                    best = min(valid, key=lambda c: (
                        c["cost_rub"] if c["cost_rub"] is not None else 10 ** 12,
                        c["time_days"] if c["time_days"] is not None else 10 ** 9,
                    ))
            else:
                best = None
            cost = _num_or_none(op.get("cost_rub"))
            days = _num_or_none(op.get("time_days"))
            if cost is None and best:
                cost = best["cost_rub"]
            if days is None and best:
                days = best["time_days"]
            chosen.append(
                {
                    "name": name or "операция",
                    "type": "transport" if is_transport else (op.get("type") or ""),
                    "cost_rub": cost,
                    "time_days": days,
                    "company": (best or {}).get("enterprise"),
                    "city": (best or {}).get("city"),
                    "from": from_city or None,
                    "to": to_city or None,
                    "km": _round2(km),
                }
            )
            op_alts.append(
                {
                    "name": name or op_type or "операция",
                    "candidates": [
                        {
                            "enterprise": c.get("enterprise"),
                            "city": c.get("city"),
                            "cost_rub": _round2(c.get("cost_rub")),
                            "time_days": c.get("time_days"),
                            "km": c.get("km"),
                            "price_unit": c.get("price_unit"),
                            "basis": c.get("basis"),
                            "limits_ok": c.get("limits_ok"),
                            "limits_note": c.get("limits_note"),
                            "source": c.get("source"),
                            "chosen": c is best,
                        }
                        for c in evaluated[:20]
                    ],
                }
            )

        ops_cost_known = bool(chosen) and all(op["cost_rub"] is not None for op in chosen)
        ops_time_known = bool(chosen) and all(op["time_days"] is not None for op in chosen)
        ops_cost = sum(op["cost_rub"] for op in chosen) if ops_cost_known else None
        ops_days = sum(op["time_days"] for op in chosen) if ops_time_known else None

        # покупка: цена за штуку либо за кг через массу
        offer = _pick_offer(node["offers"], criterion)
        unit_buy, buy_days = None, None
        if offer:
            raw = _num_from_text(offer.get("price_rub"))
            unit_kind = str(offer.get("price_unit") or "unit").strip().lower()
            weight = _num_or_none(node.get("weight_kg"))
            if raw is not None:
                if unit_kind == "kg":
                    unit_buy = raw * weight if weight else None
                else:
                    unit_buy = raw
            buy_days = _num_from_text(offer.get("lead_days"))

        offer_alts = []
        weight_all = _num_or_none(node.get("weight_kg"))
        for o in node.get("offers") or []:
            if not isinstance(o, dict):
                continue
            raw_o = _num_from_text(o.get("price_rub"))
            unit_o = str(o.get("price_unit") or "unit").strip().lower()
            buy_o = raw_o * weight_all if unit_o == "kg" and weight_all else (raw_o if unit_o != "kg" else None)
            offer_alts.append(
                {
                    "company": o.get("company"),
                    "city": o.get("city"),
                    "price_rub": _round2(raw_o),
                    "price_unit": unit_o,
                    "unit_buy": _round2(buy_o),
                    "lead_days": _num_from_text(o.get("lead_days")),
                    "basis": o.get("basis"),
                    "chosen": o is offer,
                }
            )

        # перевозки купленного узла входят в его цену и срок
        if node["state"] == "buy":
            if ops_cost is not None and unit_buy is not None:
                unit_buy = _round2(unit_buy + ops_cost)
            elif ops_cost not in (None, 0):
                unit_buy = None
            if ops_days is not None and buy_days is not None:
                buy_days = buy_days + ops_days
            elif ops_days not in (None, 0):
                buy_days = None

        inputs_cost, inputs_known, input_days = 0.0, True, []
        for child in node["children"]:
            rec = records.get(child["id"]) or {}
            if rec.get("unit_cost") is None:
                inputs_known = False
            else:
                inputs_cost += float(rec["unit_cost"]) * float(child["qty"] or 1)
            input_days.append(rec.get("days"))

        unit_make = None
        if node["children"]:
            # сборка: свой маршрут может быть пуст — тогда это только входы
            if inputs_known and (not chosen or ops_cost is not None):
                unit_make = (ops_cost or 0.0) + inputs_cost
        elif chosen and ops_cost is not None:
            unit_make = ops_cost

        if node["children"]:
            if any(d is None for d in input_days) or not ops_time_known:
                make_days = None
            else:
                make_days = max(input_days) + (ops_days or 0)
        else:
            make_days = ops_days if ops_time_known else None

        state = node["state"]
        if node["children"] and state != "buy":
            # узел с составом — всегда производство (сборка), даже если целиком его не купить
            state = "make"
        if state == "gap":
            # пробел: предложение отозвано или его нет — цену не показываем,
            # иначе в схеме у пробела стоит цена, которой никто не подтверждал
            unit_buy, unit_make, buy_days, make_days = None, None, None, None
        if state == "buy":
            unit_cost, days = unit_buy, buy_days
        elif state == "make":
            unit_cost, days = unit_make, make_days
        else:
            unit_cost, days = None, None

        compare = None
        if unit_buy is not None and unit_make is not None:
            diff = unit_buy - unit_make
            compare = {
                "buy_rub": _round2(unit_buy),
                "make_rub": _round2(unit_make),
                "diff_rub": _round2(diff),
                "cheaper": "buy" if diff < 0 else "make",
                "percent": _round2(abs(diff) / max(unit_buy, unit_make) * 100) if max(unit_buy, unit_make) else None,
                "buy_days": buy_days,
                "make_days": make_days,
            }

        records[node["id"]] = {
            "id": node["id"],
            "path": node["path"],
            "item": node["item"],
            "qty": node["qty"],
            "state": state,
            "verified": bool(node.get("verified")),
            "weight_kg": _round2(_num_or_none(node.get("weight_kg"))),
            "unit_buy": _round2(unit_buy),
            "unit_make": _round2(unit_make),
            "unit_cost": _round2(unit_cost),
            "total_rub": _round2(unit_cost * float(node["qty"] or 1)) if unit_cost is not None else None,
            "days": days,
            "compare": compare,
            "ops": [
                {
                    "name": op["name"],
                    "type": op.get("type"),
                    "company": op["company"],
                    "cost_rub": _round2(op["cost_rub"]),
                    "time_days": op["time_days"],
                    "from": op.get("from"),
                    "to": op.get("to"),
                    "km": op.get("km"),
                }
                for op in chosen
            ],
            "offer": {
                "company": offer.get("company"),
                "city": offer.get("city"),
                "price_rub": _round2(_num_from_text(offer.get("price_rub"))),
                "price_unit": offer.get("price_unit") or "unit",
                "lead_days": offer.get("lead_days"),
                "terms": offer.get("terms"),
                "offers_total": len(node["offers"]),
            }
            if offer
            else None,
            "alternatives": {"offers": offer_alts, "ops": op_alts},
            "children": [c["id"] for c in node["children"]],
        }

    for root in roots:
        walk(root)

    def slowest_chain(node):
        best_child, best_days = None, -1.0
        for child in node["children"]:
            child_days = (records.get(child["id"]) or {}).get("days")
            if child_days is not None and float(child_days) > best_days:
                best_child, best_days = child, float(child_days)
        if best_child is None:
            return [node["id"]]
        return [node["id"]] + slowest_chain(best_child)

    critical = []
    for root in roots:
        critical.extend(slowest_chain(root))

    transitions = []
    for rec in records.values():
        for op in rec.get("ops") or []:
            if op.get("type") != "transport":
                continue
            transitions.append(
                {
                    "from": op.get("from"),
                    "to": op.get("to"),
                    "km": op.get("km"),
                    "carrier": op.get("company"),
                    "price_rub": op.get("cost_rub"),
                    "days": op.get("time_days"),
                    "node": rec["id"],
                }
            )
    km_known = all(t["km"] is not None for t in transitions)
    price_known = all(t["price_rub"] is not None for t in transitions)
    total_km = _round2(sum(float(t["km"]) for t in transitions)) if transitions and km_known else None
    logistics_rub = _round2(sum(float(t["price_rub"]) for t in transitions)) if transitions and price_known else None

    totals_cost = None
    root_records = [records.get(r["id"]) for r in roots]
    if roots and all(rec and rec.get("total_rub") is not None for rec in root_records):
        totals_cost = sum(rec["total_rub"] for rec in root_records)
    root_days = [rec.get("days") for rec in root_records if rec]
    totals_days = max(root_days) if root_days and all(d is not None for d in root_days) else None

    return records, {"cost_rub": _round2(totals_cost), "days": totals_days, "logistics_km": total_km, "logistics_rub": logistics_rub}, critical, transitions


def _validate(state: dict):
    problems = []
    for key in LIST_KEYS:
        if key in state and not isinstance(state[key], list):
            problems.append(f"'{key}' должен быть списком")
    if "round" in state and not isinstance(state["round"], dict):
        problems.append("'round' должен быть объектом")
    if isinstance(state.get("round"), dict):
        number = state["round"].get("number")
        if number is not None and not isinstance(number, int):
            problems.append("'round.number' должен быть целым числом")
        budget = state["round"].get("budget")
        if budget is not None and (not isinstance(budget, int) or budget < 0):
            problems.append("'round.budget' должен быть целым числом >= 0")
    for gap in state.get("gaps") or []:
        if not isinstance(gap, dict) or not gap.get("description"):
            problems.append("каждый пробел должен быть объектом с полем 'description'")
            break
    for part in state.get("parts") or []:
        if not isinstance(part, dict) or not part.get("name"):
            problems.append("каждая деталь должна быть объектом с полем 'name'")
            break
    for ckey, cval in (state.get("cycles") or {}).items():
        if not isinstance(cval, dict):
            problems.append("каждый цикл в 'cycles' должен быть объектом")
            break
        if cval.get("kind") and cval["kind"] not in CYCLE_KINDS:
            problems.append("'cycles.%s.kind' — одно из: " % ckey + ", ".join(CYCLE_KINDS))
            break
        if cval.get("status") and cval["status"] not in CYCLE_STATUSES:
            problems.append("'cycles.%s.status' — одно из: " % ckey + ", ".join(CYCLE_STATUSES))
            break
    cycle = state.get("cycle")
    if cycle is not None:
        if not isinstance(cycle, dict):
            problems.append("'cycle' должен быть объектом")
        else:
            if cycle.get("kind") and cycle["kind"] not in CYCLE_KINDS:
                problems.append("'cycle.kind' — одно из: " + ", ".join(CYCLE_KINDS))
            if cycle.get("status") and cycle["status"] not in CYCLE_STATUSES:
                problems.append("'cycle.status' — одно из: " + ", ".join(CYCLE_STATUSES))
            if cycle.get("attempt") is not None and not isinstance(cycle["attempt"], int):
                problems.append("'cycle.attempt' должен быть целым числом")
            if cycle.get("gaps") is not None and not isinstance(cycle["gaps"], list):
                problems.append("'cycle.gaps' должен быть списком")
    return problems


def _summary(state: dict) -> str:
    lines = []
    rnd = state.get("round") or {}
    lines.append(
        f"Раунд {rnd.get('number', 0)} из {rnd.get('budget', 0)} · статус: {rnd.get('status', '—')}"
        + (f" · цель: {rnd.get('goal')}" if rnd.get("goal") else "")
    )
    opens = open_cycles(state)
    if len(opens) > 1:
        lines.append("Открыто циклов: %d (%s)" % (
            len(opens), ", ".join(str(c.get("node") or c.get("kind")) for c in opens)))
    cyc = state.get("cycle") or {}
    if cyc.get("kind"):
        lines.append(
            f"Цикл: {cyc.get('kind')} · попытка {cyc.get('attempt', 0)} из {cyc.get('budget', 0)}"
            f" · статус: {cyc.get('status', '—')}"
            + (f" · узел: {cyc.get('node')}" if cyc.get("node") else "")
            + (f" · цель: {cyc.get('goal')}" if cyc.get("goal") else "")
        )
        if cyc.get("gaps"):
            lines.append(f"  замечания к исправлению ({len(cyc['gaps'])}):")
            for gap in cyc["gaps"]:
                lines.append(f"  - {gap.get('text')}" + (f" [{gap.get('node')}]" if gap.get("node") else ""))
    lines.append(f"Режим: {state.get('mode') or 'не задан'}")
    opt = state.get("optimization") or {}
    lines.append(f"Параметр оптимизации: {opt.get('param') or 'не задан'} {opt.get('value') or ''}".rstrip())

    gaps = state.get("gaps") or []
    open_gaps = [g for g in gaps if g.get("status", "open") != "closed"]
    if open_gaps:
        lines.append(f"Открытые пробелы ({len(open_gaps)}):")
        for gap in open_gaps:
            mark = "БЛОКИРУЮЩИЙ" if gap.get("blocking") else "неблокирующий"
            lines.append(f"  - [{mark}] {gap.get('scope', '—')}: {gap.get('description')}")
    else:
        lines.append("Открытых пробелов нет")

    operations = state.get("operations") or []
    if operations:
        lines.append(f"Операции в цепочке: {len(operations)}")
    if state.get("assumptions"):
        lines.append(f"Допущения: {len(state['assumptions'])}")
    return "\n".join(lines)


CITY_COORDS = {
    "москва": (55.7558, 37.6173),
    "подольск": (55.4312, 37.5447),
    "тула": (54.1961, 37.6182),
    "санкт-петербург": (59.9343, 30.3351),
    "санкт петербург": (59.9343, 30.3351),
    "спб": (59.9343, 30.3351),
    "петербург": (59.9343, 30.3351),
    "екатеринбург": (56.8389, 60.6057),
    "киров": (58.6035, 49.6680),
    "нижний новгород": (56.3269, 44.0059),
    "новосибирск": (55.0084, 82.9357),
    "казань": (55.7963, 49.1088),
    "самара": (53.1959, 50.1002),
    "ростов-на-дону": (47.2357, 39.7015),
    "уфа": (54.7388, 55.9721),
    "пермь": (58.0105, 56.2502),
    "челябинск": (55.1644, 61.4368),
}


def _city_key(city: str) -> str:
    c = (city or "").strip().lower()
    c = c.replace("г.", "").replace("город", "").replace(".", "").strip()
    return " ".join(c.split())


def _coords(city: str):
    return CITY_COORDS.get(_city_key(city))


def _haversine_km(a, b) -> float:
    from math import asin, cos, radians, sin, sqrt

    lat1, lon1 = a
    lat2, lon2 = b
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    h = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(min(1.0, h)))


def _num(v) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(str(v).replace(",", "."))
    except Exception:
        return None


def _natural_key(op: dict) -> tuple:
    num = str(op.get("number") or "")
    digits = "".join(ch for ch in num if ch.isdigit())
    return (int(digits) if digits else 10**6, num)


class Tools:
    class Valves(BaseModel):
        DEFAULT_ROUND_BUDGET: int = 6
        MAX_PART_CHARS: int = 200_000
        ENABLE_WRITE: bool = True

    def __init__(self):
        self.valves = self.Valves()
        self._ddl_done = False

    # --- внутреннее ---------------------------------------------------------

    async def _ensure_tables(self, session):
        """Создать таблицы при первой записи. На чтение не влияет."""
        if self._ddl_done:
            return
        for statement in DDL:
            await session.execute(text(statement))
        # старая таблица кандидатов ключевалась по операции: переводим на ключ узла
        cols = (await session.execute(text("PRAGMA table_info(chain_candidate)"))).all()
        names = {str(c[1]) for c in cols}
        if cols and "node_id" not in names:
            await session.execute(text("ALTER TABLE chain_candidate RENAME TO chain_candidate_old"))
            await session.execute(text(CANDIDATE_DDL))
            await session.execute(
                text(
                    "INSERT INTO chain_candidate (chat_id, node_id, operation, operation_type, candidates, note, updated_at) "
                    "SELECT chat_id, '', operation, operation_type, candidates, note, updated_at FROM chain_candidate_old"
                )
            )
            await session.execute(text("DROP TABLE chain_candidate_old"))
        # новые колонки узлов: верификация и масса
        offer_cols = {str(c[1]) for c in (await session.execute(text("PRAGMA table_info(chain_offer)"))).all()}
        if offer_cols and "price_unit" not in offer_cols:
            await session.execute(text("ALTER TABLE chain_offer ADD COLUMN price_unit TEXT NOT NULL DEFAULT 'unit'"))
        node_cols = {str(c[1]) for c in (await session.execute(text("PRAGMA table_info(chain_node)"))).all()}
        for col, ddl in (
            ("verified", "verified INTEGER NOT NULL DEFAULT 0"),
            ("weight_kg", "weight_kg REAL"),
        ):
            if node_cols and col not in node_cols:
                await session.execute(text(f"ALTER TABLE chain_node ADD COLUMN {ddl}"))
        await session.commit()
        self._ddl_done = True

    @staticmethod
    async def _tables_present(session) -> bool:
        row = (
            await session.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='chain_state'")
            )
        ).first()
        return row is not None

    async def _write_ready(self, session) -> Optional[str]:
        """Проверить, что таблицы есть и в них можно писать. Возвращает текст ошибки или None."""
        try:
            await self._ensure_tables(session)
        except Exception as e:
            return f"таблицы состояния недоступны для записи: {e}"
        return None

    def _chat(self, chat_id: Optional[str], __chat_id__: Optional[str]) -> str:
        resolved = (chat_id or "").strip() or (__chat_id__ or "").strip()
        if not resolved:
            raise ValueError("нет идентификатора чата: передай chat_id явно")
        return resolved

    async def _root_chat(self, cid: str) -> str:
        """Песочница общая для оркестратора и его суб-агентов.

        Суб-агент работает в своём чате (у него свой chat_id), поэтому состояние и
        позиции, записанные им, иначе оказываются в другой строке, чем у родителя, и
        верификатор не находит отчёты. У суб-агентского чата в колонке meta записан
        parent_chat_id — поднимаемся по нему до первого не-внутреннего чата.
        """
        try:
            from open_webui.internal.db import get_async_db

            async with get_async_db() as session:
                for _ in range(6):
                    row = (
                        await session.execute(
                            text("SELECT meta FROM chat WHERE id = :cid"), {"cid": cid}
                        )
                    ).first()
                    if not row or not row[0]:
                        break
                    try:
                        meta = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                    except Exception:
                        break
                    if not isinstance(meta, dict) or meta.get("internal") is not True:
                        break
                    parent = str(meta.get("parent_chat_id") or "").strip()
                    if not parent or parent == cid:
                        break
                    cid = parent
        except Exception:
            return cid
        return cid

    async def _resolve_chat(self, chat_id: Optional[str], __chat_id__: Optional[str]) -> str:
        """Итоговый ключ песочницы: явный chat_id либо текущий, поднятый до родителя."""
        return await self._root_chat(self._chat(chat_id, __chat_id__))

    # --- инструменты --------------------------------------------------------

    async def state_get(
        self,
        section: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Прочитать состояние цикла. Вызывать перед каждым раундом и после пробелов, чтобы не держать реестр в голове.

        Песочница общая: суб-агенты читают и пишут то же состояние и те же позиции, что и оркестратор.

        :param section: Пустая строка — всё состояние и сводка. Либо один раздел: summary, round, mode, optimization, parts, operations, gaps, assumptions, decisions, sources.
        :param chat_id: Необязательно: читать состояние другого чата (например для сверки).
        :return: JSON с состоянием и текстовой сводкой
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps(
                        {
                            "chat_id": cid,
                            "exists": False,
                            "state": DEFAULT_STATE,
                            "summary": "Состояние не заведено. Вызови state_init.",
                        },
                        ensure_ascii=False,
                    )
                row = (
                    await session.execute(
                        text("SELECT state, version, updated_at FROM chain_state WHERE chat_id = :cid"),
                        {"cid": cid},
                    )
                ).first()
            if not row:
                return json.dumps(
                    {
                        "chat_id": cid,
                        "exists": False,
                        "state": DEFAULT_STATE,
                        "summary": "Состояние не заведено. Вызови state_init.",
                    },
                    ensure_ascii=False,
                )
            state = row[0] if isinstance(row[0], dict) else json.loads(row[0])
            section = (section or "").strip().lower()
            tree = None
            if section in ("", "all", "tree", "summary"):
                tree = await self._tree_payload(session, cid)
            payload = state if not section or section == "all" else state.get(section)
            return json.dumps(
                {
                    "chat_id": cid,
                    "exists": True,
                    "version": row[1],
                    "updated_at": row[2],
                    "section": section or "all",
                    "state": payload,
                    "summary": _summary(state) if section in ("", "all", "summary") else None,
                    "tree": tree,
                    "tree_text": tree.get("text") if tree else None,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("state_get error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    # --- снимок состояния и гейт шага ----------------------------------
    PAUSE_KEYS = {
        "split_ask": "split",
        "choose_expand": "expand",
        "clarify_ask": "clarify",
        "ask_continue": "continue",
    }

    async def _snapshot(self, session, cid, state=None):
        """Лёгкий снимок для автомата: только то, что читают предикаты."""
        if state is None:
            state, _ = await self._load_state(session, cid)
        state = state or {}
        cols = await self._node_columns(session)
        verified_col = ", verified" if "verified" in cols else ", 0 AS verified"
        rows = (
            await session.execute(
                text(
                    "SELECT id, parent_id, item, state, kind, route, note, updated_at"
                    + verified_col
                    + " FROM chain_node WHERE chat_id = :cid"
                ),
                {"cid": cid},
            )
        ).mappings().all()
        offers = dict(
            (
                await session.execute(
                    text("SELECT node_id, COUNT(*) FROM chain_offer WHERE chat_id = :cid GROUP BY node_id"),
                    {"cid": cid},
                )
            ).all()
        )
        offer_changed = (
            await session.execute(
                text("SELECT MAX(updated_at) FROM chain_offer WHERE chat_id = :cid"), {"cid": cid}
            )
        ).scalar() or 0
        try:
            cand_changed = (
                await session.execute(
                    text("SELECT MAX(updated_at) FROM chain_candidate WHERE chat_id = :cid"), {"cid": cid}
                )
            ).scalar() or 0
        except Exception:
            cand_changed = 0

        parts = {}
        try:
            part_rows = (
                await session.execute(
                    text("SELECT name, content, updated_at FROM chain_part WHERE chat_id = :cid"), {"cid": cid}
                )
            ).all()
        except Exception:
            part_rows = []
        for name, content, at in part_rows:
            low = str(content or "").upper()
            parts[str(name)] = {
                "ok": "ЗАКРЫТО" in low or "ПРИНЯТО" in low,
                "rejected": "ОТКЛОН" in low or "БРАК" in low,
                "at": int(at or 0),
            }

        nodes = []
        for r in rows:
            route = _json(r["route"], []) or []
            ops = route.get("operations") if isinstance(route, dict) else route
            ops = ops or []
            with_basis = bool(ops) and all(
                str((op or {}).get("basis") or "").strip()
                and not str((op or {}).get("basis") or "").strip().lower().startswith("пробел")
                for op in ops
            )
            nodes.append(
                {
                    "id": r["id"],
                    "parent": r["parent_id"] or "",
                    "item": r["item"],
                    "kind": r["kind"] or "part",
                    "state": r["state"] or "open",
                    "note": r["note"] or "",
                    "offers": int(offers.get(r["id"], 0)),
                    "route_ops": len(ops),
                    "route_with_basis": with_basis,
                    "verified": bool(r["verified"]),
                }
            )

        root_at = 0
        for r in rows:
            if not (r["parent_id"] or ""):
                root_at = int(r["updated_at"] or 0)
                break
        parents = {str(n.get("parent") or "") for n in nodes if n.get("parent")}
        for node in nodes:
            node["has_children"] = node["id"] in parents

        result = ((state.get("optimization") or {}).get("result") or {}) if isinstance(state, dict) else {}
        node_changed = max((int(r["updated_at"] or 0) for r in rows), default=0)
        return {
            "step": state.get("step") or "init",
            "nodes": nodes,
            "answers": dict(state.get("answers") or {}),
            "parts": parts,
            "cycles": dict(state.get("cycles") or {}),
            "cycle": state.get("cycle") or {},
            "cycle_starts": dict(state.get("cycle_starts") or {}),
            "budgets": dict(state.get("budgets") or {}),
            "calls": list(state.get("calls") or []),
            "tree_at": root_at,
            "calc_at": int(result.get("computed_at") or 0),
            "diagram_at": int((state.get("ui") or {}).get("last_diagram_at") or 0),
            "data_changed_at": max(node_changed, int(offer_changed or 0), int(cand_changed or 0)),
            "chosen": list(state.get("chosen") or []),
            "expected_children": int(state.get("expected_children") or 0),
            "expand_pause_at": int(state.get("expand_pause_at") or 0),
            "expand_touched": int(state.get("expand_touched") or 0),
            "unplanned": state.get("unplanned"),
        }

    async def _answer_from_chat(self, session, cid):
        """Ответы ask_user и проваленных chain_ask из JSON чата: список по порядку.

        Опознаём ответ по call_id, а не по времени: несколько карточек живут в одном
        сообщении ассистента и делят его timestamp — по времени их не различить.

        Успешный chain_ask двигает шаг сам и сюда не попадает. А вот карточка,
        которую chain_ask держал дольше timeout_ms, помечена failed: её ответ иначе
        пропал бы, хотя пользователь его дал.
        """
        try:
            row = (await session.execute(text("SELECT chat FROM chat WHERE id = :cid"), {"cid": cid})).first()
            if not row or not row[0]:
                return []
            data = row[0] if isinstance(row[0], dict) else json.loads(row[0])
            messages = ((data.get("history") or {}).get("messages") or {})
            found = []
            for message in messages.values():
                output = message.get("output") or []
                if not isinstance(output, list):
                    continue
                at = int(message.get("timestamp") or 0)
                order = 0
                calls = {}
                for item in output:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "function_call" and item.get("name") in ("ask_user", "chain_ask"):
                        # успешный chain_ask уже закрыл паузу; читаем только тот,
                        # что провалился по таймауту, иначе ответ на карточку пропадёт
                        if item.get("name") == "chain_ask" and item.get("status") not in ("failed", "error"):
                            continue
                        order += 1
                        calls[item.get("call_id") or item.get("id")] = item
                    if item.get("type") != "function_call_output":
                        continue
                    call_id = item.get("call_id")
                    if call_id not in calls:
                        continue
                    raw = item.get("output")
                    payload_text = ""
                    if isinstance(raw, list):
                        payload_text = " ".join(
                            str(part.get("text") or "") for part in raw if isinstance(part, dict)
                        )
                    elif isinstance(raw, str):
                        payload_text = raw
                    if not payload_text.strip():
                        continue
                    try:
                        parsed = json.loads(payload_text)
                    except Exception:
                        parsed = None
                    if not isinstance(parsed, dict) or parsed.get("status") != "answered":
                        continue
                    pieces = []
                    for value in (parsed.get("answers") or {}).values():
                        if isinstance(value, dict):
                            pieces.append(str(value.get("label") or value.get("text") or ""))
                        else:
                            pieces.append(str(value))
                    joined = "; ".join(piece for piece in pieces if piece)
                    if joined:
                        found.append({"call_id": str(call_id), "at": at, "order": order, "text": joined})
            found.sort(key=lambda x: (x["at"], x["order"]))
            return found
        except Exception:
            log.exception("не удалось прочитать ответ ask_user")
            return []

    def _hint(self, state) -> dict:
        """Единый хвост ответа: где мы, что делать и что разрешено."""
        state = state if isinstance(state, dict) else {}
        hint_cycles = open_cycles(state) if isinstance(state, dict) else []
        step = state.get("step") or "init"
        body = STEPS.get(step, {})
        snap = {
            "step": step,
            "nodes": [],
            "answers": dict(state.get("answers") or {}),
            "parts": {},
            "cycle_starts": dict(state.get("cycle_starts") or {}),
            "budgets": dict(state.get("budgets") or {}),
            "calls": list(state.get("calls") or []),
            "calc_at": 0,
            "diagram_at": int((state.get("ui") or {}).get("last_diagram_at") or 0),
            "data_changed_at": 0,
        }
        try:
            instr = self._instruction(step, snap, state)
        except Exception:
            instr = {}
        hint = {
            "schema": SCHEMA_VERSION,
            "step": step,
            "do": instr.get("say") or body.get("title") or "",
            "call": instr.get("call"),
            "allow": list(body.get("allow") or []),
        }
        if hint_cycles:
            # несколько циклов раскрытия идут параллельно: модель должна видеть, кто ждёт вердикта
            hint["cycles_open"] = [
                {"node": c.get("node"), "kind": c.get("kind"), "attempt": c.get("attempt")}
                for c in hint_cycles
            ]
        no_route = [str(x) for x in (state.get("warn_assembly") or [])]
        if no_route and step in ("expand_build", "expand_verify", "offers", "calc"):
            hint["warning_assembly"] = (
                "у узлов с составом нет маршрута сборки: "
                + ", ".join(no_route)
                + " — добавь операцию «Сборка» (и при необходимости «Контроль») через node_set, "
                "основание — согласованное разбиение или ГОСТ на сборку"
            )
        stray = state.get("stray_answer") or {}
        if stray and int(stray.get("at") or 0) > int(state.get("answer_seen_at") or 0):
            hint["warning"] = (
                "вопрос был задан вне шага-паузы, ответ не принят: спрашивай только на шаге, "
                "где пауза объявлена"
            )
        return hint

    def _children_now(self, snap: dict, root_id: str) -> list[str]:
        return [str(n.get("item")) for n in (snap.get("nodes") or []) if n.get("parent") == root_id]

    def _instruction(self, step: str, snap: dict, state: dict) -> dict:
        """Что именно сделать на шаге: последовательность готовых вызовов и запреты."""
        base = self._instruction_base(step, snap, state)
        nodes = snap.get("nodes") or []
        root = next((n for n in nodes if not n.get("parent")), None)
        root_id = (root or {}).get("id") or "n1"
        expected = int(snap.get("expected_children") or 0)
        have = self._children_now(snap, root_id)
        missing = max(0, expected - len(have)) if expected else 0

        steps = []
        forbid = []

        if step == "init":
            forbid = [
                {"tool": "nodes_init", "why": "сначала разбери вложение через cad_analyzer или задай state_init; корень заводится после разбора"},
                {"tool": "node_add", "why": "до разбора состава и корня node_add запрещён"},
            ]

        if step == "split_build":
            steps.append(
                {
                    "tool": "node_add",
                    "args": {"parent": root_id, "item": "<название части>", "qty": 1},
                    "once": "по одному вызову на каждую часть из ответа пользователя",
                }
            )
            forbid = [
                {"tool": "cycle_start", "why": "сначала запиши ВЕСЬ состав — проверка идёт после него"},
                {"tool": "node_set", "why": "состояния узлов решаются на шаге раскрытия, не на записи состава"},
            ]
            if missing:
                base["say"] = (
                    f"Записано {len(have)} из {expected} частей: {', '.join(have) or '—'}. "
                    f"Добавь ещё {missing} через node_add — по одному вызову на часть."
                )
            else:
                base["say"] = f"Состав записан ({', '.join(have)}). Дальше проверка разбиения."

        elif step == "root_diagram":
            forbid = [
                {
                    "tool": "node_add",
                    "why": "первый экран — один корень; состав добавляется после согласованного разбиения",
                }
            ]

        elif step == "root_offer":
            steps = [
                {
                    "tool": "offer_save",
                    "args": {"node": root_id, "company": "<из базы дословно>", "price_rub": 0, "lead_days": 0, "basis": "<цитата>"},
                    "once": "если продавец найден",
                },
                {
                    "tool": "node_mark_gap",
                    "args": {"node": root_id, "reason": "нет продавца в базе предприятий", "sources": "<проверенные компании>"},
                    "once": "если продавца нет",
                },
            ]
            forbid = [{"tool": "node_add", "why": "состав обсуждается после того, как решено с покупкой целиком"}]

        elif step == "split_verify":
            verdict = _verdict(snap, "split")
            if verdict and verdict.get("ok"):
                base["say"] = "Верификатор принял разбиение: закрой цикл через cycle_accept."
                base["call"] = {
                    "tool": "cycle_accept",
                    "arguments": {"verdict": "ЗАКРЫТО", "note": "верификатор подтвердил полноту разбиения"},
                }
            elif verdict:
                base["say"] = (
                    "Верификатор вернул замечания: зафиксируй брак через cycle_reject — перенеси замечания "
                    "отчёта в gaps структурой [{code, text, node}], не порождай верификатора заново. "
                    "chain_ask сейчас запрещён: это не шаг вопроса, брак фиксируется сразу."
                )
                base["call"] = {
                    "tool": "cycle_reject",
                    "arguments": {
                        "gaps": '[{"code": "no_fasteners", "text": "<замечание верификатора>", "node": "n1"}]',
                        "note": "<вердикт верификатора>",
                    },
                }
                forbid.extend(
                    [
                        {"tool": "chain_ask", "why": "не шаг вопроса: брак разбиения фиксируется через cycle_reject"},
                        {"tool": "cycle_accept", "why": "верификатор вернул замечания, а не закрытие"},
                        {"tool": "delegate_task", "why": "вердикт уже свежий из истории, новый верификатор не нужен"},
                        {"tool": "part_get", "why": "отчёт верификатора уже в контексте"},
                    ]
                )
            else:
                stale = any(str(k).lower().startswith("вердикт-split") for k in (snap.get("parts") or {}))
                base["say"] = (
                    "Породи верификатора разбиения через delegate_task и сохрани его вердикт в «вердикт-split», "
                    "затем cycle_accept. split_check не заменяет верификатора: содержательную полноту оценивает суб-агент."
                )
                if stale:
                    base["say"] += (
                        " Прежний «вердикт-split» записан до cycle_start и устарел — cycle_accept его не примет, "
                        "нужен новый отчёт верификатора после старта цикла."
                    )
                base["call"] = {
                    "tool": "delegate_task",
                    "arguments": {
                        "task": "Ты суб-агент, не оркестратор. Проверь полноту разбиения: все части изделия учтены, "
                        "количества верны, лишних нет. Сохрани отчёт через part_save под именем «вердикт-split» "
                        "и начни его строкой «Вердикт: ЗАКРЫТО» либо перечисли замечания.",
                        "background": False,
                    },
                }
                forbid.extend(
                    [
                        {"tool": "split_check", "why": "формальная проверка не заменяет вердикт верификатора; нужен delegate_task"},
                        {"tool": "cycle_accept", "why": "нет свежего вердикта верификатора после cycle_start"},
                        {"tool": "part_get", "why": "сначала поручи верификатору проверить разбиение"},
                    ]
                )
            steps = [
                {
                    "tool": "delegate_task",
                    "args": {
                        "task": "Ты суб-агент, не оркестратор. Проверь полноту разбиения: все части изделия учтены, "
                        "количества верны, лишних нет. Сохрани отчёт через part_save под именем «вердикт-split» "
                        "и начни его строкой «Вердикт: ЗАКРЫТО» либо перечисли замечания.",
                        "background": False,
                    },
                },
                {"tool": "cycle_accept", "args": {}, "once": "после отчёта верификатора"},
            ]
            forbid = [{"tool": "node_add", "why": "состав уже записан; правки — только после брака от верификатора"}]

        elif step == "expand_build":
            pending = [
                n for n in nodes
                if n.get("parent") and n.get("kind") != "material" and n.get("state") in ("open", "gap")
                and (not snap.get("chosen") or n.get("id") in (snap.get("chosen") or []))
            ]
            steps = [
                {"tool": "cycle_start", "args": {"kind": "expand", "node": "<id узла>", "goal": "раскрыть в производство"}},
                {
                    "tool": "node_set",
                    "args": {
                        "node": "<id узла>",
                        "state": "make",
                        "route": '[{"name": "Токарная", "basis": "ГОСТ ..."}]',
                    },
                },
                {
                    "tool": "candidates_save",
                    "args": {
                        "operation": "<операция>",
                        "node_id": "<id узла>",
                        "candidates": '[{"enterprise": "...", "city": "...", "rate_rub_hour": 1000, "hours_est": 1.0, "time_days": 2, "limits_ok": true, "basis": "..."}]',
                    },
                    "once": "по каждой операции; перевозчик — такая же операция",
                },
                {
                    "tool": "offer_save",
                    "args": {"node": "<id узла>", "company": "<из базы>", "price_rub": 0, "lead_days": 0, "basis": "<цитата>"},
                    "once": "если узел покупается",
                },
                {"tool": "node_mark_gap", "args": {"node": "<id узла>", "reason": "<почему производства нет>", "sources": "<что проверил>"}},
            ]
            if pending:
                names = "; ".join(f"{n['item']} [{n['id']}]" for n in pending[:8])
                base["say"] = (
                    "Раскрывай все узлы сразу: cycle_start(node=...) на каждый, затем ОДИН chain_fanout с "
                    "аналитиками всех узлов, потом ОДИН chain_fanout с верификаторами, затем cycle_accept(node=...) "
                    "по каждому. Покупные заготовки документируй offer_save по ходу. Ждут решения: " + names
                    + ". Первый вызов — cycle_start или chain_fanout; не вызывай query_knowledge_files и "
                    "grep_knowledge_files: анализ базы идёт внутри суб-агентов."
                )
                # готовый вызов на всех узлов — чтобы модель не запускала по одному
                base["call"] = {
                    "tool": "chain_fanout",
                    "arguments": {
                        "tasks": [
                            {
                                "task": "Аналитик узла «%s» [%s]: материал (факт или оценка), маршрут операций с "
                                "основаниями (ГОСТ/ТУ/пользователь), оборудование, требования, кандидаты по операциям "
                                "из базы предприятий. Отчёт сохрани через part_save под именем «аналитик-%s»."
                                % (n["item"], n["id"], n["item"])
                            }
                            for n in pending[:8]
                        ]
                    },
                }
            forbid = []

        elif step == "offers":
            # узлы, которые пользователь не выбрал на choose_expand, — законный
            # конец ветки (open), а не ожидание предложения: не держим из-за них шаг
            pending = [
                n for n in nodes
                if n.get("parent") and n.get("state") in ("open", "gap")
                and (not snap.get("chosen") or n.get("id") in (snap.get("chosen") or []))
            ]
            steps = [
                {"tool": "offer_save", "args": {"node": "<id узла>", "company": "<из базы>", "price_rub": 0, "lead_days": 0, "basis": "<цитата>"}},
                {"tool": "node_mark_gap", "args": {"node": "<id узла>", "reason": "<почему негде купить>", "sources": "<что проверил>"}},
            ]
            if pending:
                first = pending[0]
                base["say"] = (
                    "Без решения: "
                    + "; ".join(f"{n['item']} [{n['id']}]" for n in pending[:6])
                    + ". Первый и единственный вызов этого хода — node_mark_gap (если предложения нет либо в карточке "
                    "«по запросу» и цена не названа; при «по запросу» offer_save запрещён) или offer_save (если компания "
                    "и цена уже известны из истории). Не вызывай sandbox_grep, part_get, query_knowledge_files, "
                    "grep_knowledge_files, split_check: поиск уже выполнен, данных достаточно."
                )
                base["call"] = {
                    "tool": "node_mark_gap",
                    "arguments": {
                        "node": first["id"],
                        "reason": f"нет предложения на «{first['item']}» в базе предприятий",
                        "sources": "<что проверил: компании из базы>",
                    },
                }
            forbid = [
                {"tool": "node_add", "why": "состав уже определён"},
                {"tool": "sandbox_grep", "why": "не нужен: данных достаточно в контексте"},
                {"tool": "part_get", "why": "не нужен: отчёты уже в контексте, сначала закрой узел"},
                {"tool": "query_knowledge_files", "why": "поиск по базе выполнен; сначала закрой узел"},
                {"tool": "grep_knowledge_files", "why": "поиск по базе выполнен; сначала закрой узел"},
                {"tool": "split_check", "why": "разбиение уже проверено и принято; сейчас шаг предложений"},
                {"tool": "chain_calc", "why": "расчёт идёт после того, как все узлы закрыты предложением или пробелом"},
            ]

        elif step == "expand_verify":
            used = int((snap.get("budgets") or {}).get("expand_verify:expand_build") or 0)
            verdict = _verdict(snap, "expand")
            cycle = snap.get("cycle") if (snap.get("cycle") or {}).get("kind") == "expand" else None
            if not cycle:
                cycles = [c for c in (snap.get("cycles") or {}).values() if c.get("kind") == "expand"]
                cycle = cycles[-1] if cycles else None
            own = _expand_verdict_for(snap, cycle) if cycle else verdict
            node_ref = str((cycle or {}).get("node") or "<id узла>")
            if used >= BACK_BUDGET and verdict and verdict.get("rejected"):
                base["say"] = (
                    "Попытки раскрытия исчерпаны (3 из 3), последний вердикт верификатора — брак. "
                    "Не открывай новый цикл: задай пользователю вопрос через chain_ask — принять маршрут "
                    "как допущение, уточнить данные или оставить узел пробелом."
                )
                base["call"] = {
                    "tool": "chain_ask",
                    "arguments": {
                        "questions": [
                            {
                                "id": "expand_stop",
                                "header": "Раскрытие: попытки исчерпаны",
                                "question": "Верификатор трижды отклонил раскрытие. Как поступить с узлом?",
                                "options": [
                                    {
                                        "label": "Уточнить данные",
                                        "description": "Назвать материал, ГОСТ или оборудование уточнением в чате",
                                    },
                                    {
                                        "label": "Принять как допущение",
                                        "description": "Оставить маршрут с пометкой «оценка» и подтвердить его",
                                    },
                                    {
                                        "label": "Оставить пробелом",
                                        "description": "Записать узел как gap с причиной и списком источников",
                                    },
                                ],
                            }
                        ]
                    },
                }
            elif own and own.get("ok"):
                base["say"] = "Верификатор раскрытия принял результат: закрой цикл через cycle_accept."
                base["call"] = {
                    "tool": "cycle_accept",
                    "arguments": {"verdict": "ЗАКРЫТО", "note": "верификатор подтвердил раскрытие", "node": node_ref},
                }
                forbid.extend(
                    [
                        {"tool": "chain_ask", "why": "не шаг вопроса: вердикт уже принят, закрой цикл"},
                        {"tool": "cycle_reject", "why": "верификатор закрыл раскрытие, а не вернул брак"},
                        {"tool": "delegate_task", "why": "вердикт уже свежий из истории, новый верификатор не нужен"},
                        {"tool": "part_get", "why": "отчёт верификатора уже в контексте"},
                    ]
                )
            elif own:
                base["say"] = (
                    "Верификатор раскрытия вернул замечания: зафиксируй брак через cycle_reject по этому узлу — "
                    "перенеси замечания отчёта в gaps структурой [{code, text, node}], не порождай верификатора заново. "
                    "Попытки ещё не исчерпаны: chain_ask сейчас запрещён, брак фиксируется сразу через cycle_reject."
                )
                base["call"] = {
                    "tool": "cycle_reject",
                    "arguments": {
                        "gaps": '[{"code": "evidence", "text": "<замечание верификатора>", "node": "' + node_ref + '"}]',
                        "note": "<вердикт верификатора>",
                        "node": node_ref,
                    },
                }
                forbid.extend(
                    [
                        {"tool": "chain_ask", "why": "не шаг вопроса: при свежем браке нужен cycle_reject, вопрос — только после 3 попыток"},
                        {"tool": "cycle_accept", "why": "верификатор вернул замечания, а не закрытие"},
                        {"tool": "delegate_task", "why": "вердикт уже свежий из истории, новый верификатор не нужен"},
                        {"tool": "part_get", "why": "отчёт верификатора уже в контексте"},
                    ]
                )
            else:
                base["say"] = "Породи верификатора раскрытия через delegate_task, сохрани вердикт в «вердикт-expand», затем cycle_accept."
                foreign = any(str(k).lower().startswith("вердикт-expand") for k in (snap.get("parts") or {}))
                if foreign:
                    base["say"] += (
                        " В песочнице уже есть отчёт «вердикт-expand», но он относится к другому узлу и этот цикл "
                        "не закрывает — нужен вердиктор именно по этому узлу."
                    )
                base["call"] = {
                    "tool": "delegate_task",
                    "arguments": {
                        "task": "Ты суб-агент, не оркестратор. Проверь маршрут: основания у каждой операции, "
                        "количества, входы, кандидаты. Сохрани отчёт через part_save под именем "
                        "«вердикт-expand» со строкой «Вердикт: ЗАКРЫТО» или список замечаний.",
                        "background": False,
                    },
                }
                forbid.extend(
                    [
                        {"tool": "cycle_accept", "why": "нет свежего вердикта верификатора после cycle_start"},
                        {"tool": "chain_ask", "why": "не шаг вопроса: сначала получи вердикт верификатора"},
                        {"tool": "part_get", "why": "сначала поручи верификатору проверить раскрытие"},
                    ]
                )

        elif step == "ask_continue":
            forbid = [{"tool": "node_add", "why": "новый круг начинается после ответа пользователя"}]

        if not STEPS.get(step, {}).get("pause") and "chain_ask" not in (STEPS.get(step, {}).get("allow") or []):
            forbid.append(
                {
                    "tool": "chain_ask",
                    "why": "это не шаг вопроса: сначала закрой текущий шаг, вопрос задаётся только на шаге-паузе",
                }
            )
        base["steps"] = steps
        if base.get("call"):
            for tool in ("state_get", "nodes_get"):
                if not any(f.get("tool") == tool for f in forbid):
                    forbid.append(
                        {
                            "tool": tool,
                            "why": "ответ chain_next уже содержит шаг, состояние и дерево; сначала целевой вызов",
                        }
                    )
            if str((base.get("call") or {}).get("tool") or "") != "chain_next" and not any(
                f.get("tool") == "chain_next" for f in forbid
            ):
                forbid.append(
                    {
                        "tool": "chain_next",
                        "why": "повторный chain_next не двигает шаг: сначала выполни call.tool",
                    }
                )
        base["forbid"] = forbid
        if missing:
            base["missing"] = missing
        return base

    def _instruction_base(self, step: str, snap: dict, state: dict) -> dict:
        """Короткая формулировка шага и один главный вызов."""
        nodes = snap.get("nodes") or []
        root = next((n for n in nodes if not n.get("parent")), None)
        root_name = (root or {}).get("item") or "изделие"
        open_children = [
            n for n in nodes if n.get("parent") and n.get("state") in ("open", "gap") and n.get("kind") != "material"
        ]
        stack = snap.get("calls") or []
        subject = (stack[-1] or {}).get("subject") if stack else ""

        if step == "init":
            return {
                "say": "Разбери документацию: сначала вызови cad_analyzer по вложению (первый вызов — он; "
                "state_init тоже допустим). Корень через nodes_init заводи после разбора — это отдельный вызов.",
                "call": {"tool": "cad_analyzer", "arguments": {"__file__": "<вложение>"}},
            }

        if step == "root_diagram":
            return {
                "say": "Покажи схему одного корня: детей пока нет, состав добавляется только после согласованного разбиения.",
                "call": {"tool": "generate_chain_diagram", "arguments": {}},
            }

        if step == "root_offer":
            return {
                "say": f"Найди, кто предоставит «{root_name}» целиком. Нашёл — offer_save на корень; "
                "не нашёл — node_mark_gap с причиной и списком проверенных компаний.",
                "call": {
                    "tool": "node_mark_gap",
                    "arguments": {
                        "node": (root or {}).get("id") or "n1",
                        "reason": "нет продавца в базе предприятий",
                        "sources": "перечисли проверенные компании через запятую",
                    },
                },
            }

        if step == "split_ask":
            return {
                "say": f"Спроси пользователя, как разбивать «{root_name}». chain_ask — единственный вызов в этом ходе.",
                "call": {
                    "tool": "chain_ask",
                    "arguments": {
                        "questions": [
                            {
                                "id": "split",
                                "header": "Разбиение изделия",
                                "question": f"Как разбить «{root_name}» на составные части?",
                                "options": [
                                    {
                                        "label": "На сборочные единицы и детали",
                                        "description": "Корпус, измерительный узел и детали внутри них",
                                    },
                                    {
                                        "label": "По функциям",
                                        "description": "Корпус, механика, измерения — без деления на детали",
                                    },
                                    {
                                        "label": "Не разбивать",
                                        "description": "Оставить изделие закупкой целиком",
                                    },
                                ],
                            }
                        ]
                    },
                },
            }

        if step == "split_build":
            return {
                "say": "Запиши состав: по одному вызову node_add на каждую часть из ответа пользователя.",
                "call": {
                    "tool": "node_add",
                    "arguments": {"parent": (root or {}).get("id") or "n1", "item": "<часть>", "qty": 1},
                },
            }

        if step == "split_verify":
            return {
                "say": "Породи верификатора разбиения через delegate_task (split_check не заменяет вердикт) и сохрани "
                "его отчёт в «вердикт-split», затем cycle_accept.",
                "call": {
                    "tool": "delegate_task",
                    "arguments": {
                        "task": "Ты суб-агент, не оркестратор. Проверь разбиение изделия на полноту: все ли части "
                        "учтены, нет ли лишних, совпадают ли количества. Сохрани отчёт через part_save "
                        "под именем «вердикт-split» со строкой «Вердикт: ЗАКРЫТО» или список замечаний.",
                        "background": False,
                    },
                },
            }

        if step == "choose_expand":
            options = [
                {"label": f"Раскрыть «{n.get('item')}»", "description": "Найти производство и сравнить с покупкой"}
                for n in open_children[:3]
            ]
            if not options:
                options = [{"label": "Раскрыть все узлы", "description": "Найти производство по каждому"}]
            options.append({"label": "Только купить готовое", "description": "Ничего не раскрывать"})
            return {
                "say": "Спроси, какие узлы раскрывать. Варианты собраны из дерева — используй их как есть.",
                "call": {
                    "tool": "chain_ask",
                    "arguments": {
                        "questions": [
                            {
                                "id": "expand",
                                "header": "Какие узлы раскрывать",
                                "question": "Какие узлы раскрыть в производство?",
                                "multi_select": True,
                                "options": options[:3],
                            }
                        ]
                    },
                },
                "nodes": [n.get("id") for n in open_children[:6]],
            }

        if step == "expand_build":
            return {
                "say": "По каждому выбранному узлу: аналитик с маршрутом и основаниями, затем cycle_start(expand) "
                "и node_set(state=make). Где производства нет — node_mark_gap.",
                "call": {
                    "tool": "cycle_start",
                    "arguments": {"kind": "expand", "node": "<id узла>", "goal": "раскрыть в производство"},
                },
            }

        if step == "expand_verify":
            return {
                "say": "Породи верификатора раскрытия через delegate_task, сохрани вердикт в «вердикт-expand», затем cycle_accept.",
                "call": {
                    "tool": "delegate_task",
                    "arguments": {
                        "task": "Ты суб-агент, не оркестратор. Проверь маршрут: основания у каждой операции, "
                        "количества, входы, кандидаты. Сохрани отчёт через part_save под именем "
                        "«вердикт-expand» со строкой «Вердикт: ЗАКРЫТО» или список замечаний.",
                        "background": False,
                    },
                },
            }

        if step == "offers":
            return {
                "say": "По узлам без решения: найди предложение (offer_save) или зафиксируй пробел (node_mark_gap). "
                "Когда все решены, вызови chain_next — он переведёт на расчёт.",
                "call": {"tool": "offer_save", "arguments": {"node": "<id узла>", "company": "<из базы>", "price_rub": 0}},
            }

        if step == "calc":
            return {
                "say": "Шаг calc. Единственный вызов этого хода — chain_calc с save=true: расчёт делает код. "
                "chain_next запрещён — шаг уже расчёт.",
                "call": {"tool": "chain_calc", "arguments": {"save": "true"}},
            }

        if step == "diagram":
            return {"say": "Покажи схему — она строится из состояния.", "call": {"tool": "generate_chain_diagram", "arguments": {}}}

        if step == "ask_continue":
            return {
                "say": "Спроси, раскрываем ли дальше. chain_ask — единственный вызов в этом ходе: не пиши итоговую "
                "сводку и вопрос текстом, вызови chain_ask с вопросом и вариантами из call.arguments.",
                "call": {
                    "tool": "chain_ask",
                    "arguments": {
                        "questions": [
                            {
                                "id": "continue",
                                "header": "Дальше",
                                "question": "Раскрываем цепочку глубже?",
                                "options": [
                                    {"label": "Да, продолжить", "description": "Есть узлы, которые можно раскрыть"},
                                    {"label": "Хватит", "description": "Завершить цепочку на текущем результате"},
                                ],
                            }
                        ]
                    },
                },
            }

        if step == "clarify_ask":
            return {
                "say": f"Уточнение по «{subject or 'вопросу'}»: задай вопрос через chain_ask.",
                "call": {
                    "tool": "chain_ask",
                    "arguments": {
                        "questions": [
                            {
                                "id": "clarify",
                                "header": "Уточнение",
                                "question": f"Уточни, пожалуйста: {subject or 'не хватает данных'}",
                                "options": [
                                    {"label": "Уточню в чате", "description": "Напишите значение словами"},
                                    {"label": "Принять допущение", "description": "Продолжить с пометкой «оценка»"},
                                ],
                            }
                        ]
                    },
                },
            }

        if step == "clarify_evidence":
            answers = snap.get("answers") or {}
            clarify = answers.get("clarify")
            clarify_text = clarify if isinstance(clarify, str) else str((clarify or {}).get("value") or "")
            words = clarify_text.split()
            pattern = " ".join(words[:2]) if words else "ГОСТ"
            return {
                "say": f"Уточнение по «{subject or 'вопросу'}»: единственный первый вызов — sandbox_grep с pattern "
                f"«{pattern}»; chain_ask и grep_knowledge_files не нужны. Найденное сохрани через part_save.",
                "call": {"tool": "sandbox_grep", "arguments": {"pattern": pattern}},
            }

        if step == "clarify_apply":
            answers = snap.get("answers") or {}
            clarify = answers.get("clarify")
            clarify_text = clarify if isinstance(clarify, str) else str((clarify or {}).get("value") or "")
            no_data = any(word in clarify_text.lower() for word in ("данных нет", "нет данных", "неизвестно", "не знаю"))
            node_ref = "<id узла>"
            if no_data:
                tail = (
                    " Пользователь ответил, что данных нет: не выдумывай значение — зафиксируй пробел "
                    "или допущение с пометкой «оценка»."
                )
                call = {
                    "tool": "node_mark_gap",
                    "arguments": {
                        "node": node_ref,
                        "reason": f"данных нет: {subject or 'уточнение'}",
                        "sources": "пользователь ответил, что данных нет",
                    },
                }
            else:
                tail = ""
                note = f"оценка/источник: пользователь — {clarify_text or subject or 'уточнение'}"
                call = {"tool": "node_set", "arguments": {"node": node_ref, "note": note}}
            return {
                "say": f"Уточнение по «{subject or 'вопросу'}»: первый вызов — node_set, node_mark_gap, offer_save "
                "или node_add (см. call). chain_ask здесь не нужен." + tail,
                "call": call,
            }

        if step == "clarify_return":
            return {
                "say": "Уточнение закрыто: единственный вызов хода — chain_next {}. Возврат в вызвавший шаг; "
                "вопросы через chain_ask не задавай.",
                "call": {"tool": "chain_next", "arguments": {}},
            }

        return {"say": STEPS.get(step, {}).get("title") or step}

    async def _enter(self, session, cid, tool: str):
        """Гейт шага: двигает курсор по предикатам и проверяет, разрешён ли инструмент."""
        state, _ = await self._load_state(session, cid)
        if state is None:
            state = json.loads(json.dumps(DEFAULT_STATE))
            await self._save_state(session, cid, state)

        for key, default in (
            ("step", "init"),
            ("answers", {}),
            ("budgets", {}),
            ("calls", []),
            ("cycle_starts", {}),
        ):
            state.setdefault(key, default)

        snap = await self._snapshot(session, cid, state)

        # состав изменили (добавили/убрали узлы) — старые браки относились к другому дереву,
        # поэтому бюджет возвратов на проверку разбиения начинается заново
        root_now = _root(snap)
        children_now = len([n for n in (snap.get("nodes") or []) if n.get("parent") == root_now]) if root_now else 0
        if children_now != int(state.get("split_seen_children", -1)):
            state["split_seen_children"] = children_now
            resets = int(state.get("split_resets") or 0)
            budgets_now = dict(state.get("budgets") or {})
            if "split_verify:split_build" in budgets_now and resets < 8:
                budgets_now.pop("split_verify:split_build", None)
                state["budgets"] = budgets_now
                state["split_resets"] = resets + 1

        answers_found = await self._answer_from_chat(session, cid)
        used = [str(x) for x in (state.get("answers_used") or [])]
        # Новизна — по call_id. Время сообщения не годится: карточки ждут ответа
        # минутами, а несколько карточек делят timestamp одного сообщения.
        fresh = None
        for item in answers_found:
            if item["call_id"] in used:
                continue
            fresh = item
            break
        pending = state.get("pending_answer") or {}
        key = self.PAUSE_KEYS.get(snap.get("step") or "")

        value, at, fresh_call = None, 0, ""
        if fresh:
            value, at, fresh_call = fresh["text"], int(fresh["at"]), fresh["call_id"]
        elif key and pending and str(pending.get("call") or "") not in used:
            # ответ пришёл раньше, чем шаг стал паузой — забираем его сейчас
            value, at = pending.get("value"), int(pending.get("at") or 0)
            fresh_call = str(pending.get("call") or "")

        if fresh and not key:
            # паузы нет: сохраняем ответ, чтобы он не пропал, и помечаем вопрос как заданный не вовремя
            state["pending_answer"] = {"value": fresh["text"], "at": int(fresh["at"]), "call": fresh["call_id"]}
            state["stray_answer"] = {"value": fresh["text"], "at": int(fresh["at"]), "call": fresh["call_id"]}
            await self._save_state(session, cid, state)

        # A pause key may be answered repeatedly across rounds (notably
        # ask_continue). The call_id, not the key's prior presence, determines
        # whether this answer is new; otherwise the first "continue" answer
        # permanently masks a later "stop" answer.
        if value is not None and key and fresh_call and fresh_call not in used:
            if key == "split":
                match = re.search(r"(\d+)\s*(узел|узл|компонент|част|детал|позиц)", str(value).lower())
                if match:
                    state["expected_children"] = int(match.group(1))
            apply_answer(snap, key, {"value": value, "at": at})
            state["answers"] = snap["answers"]
            state["step"] = snap["step"]
            state["pause_since"] = 0
            state["answer_seen_at"] = at
            if fresh_call:
                state["answers_used"] = (used + [fresh_call])[-50:]
            state.pop("pending_answer", None)
            if key == "expand":
                state["expand_pause_at"] = at
                state["expand_touched"] = 0
                state["chosen"] = _pick_nodes(str(value or ""), snap.get("nodes") or [])

        # ожидание по составу восстанавливаем из уже записанного ответа
        if not state.get("expected_children"):
            split_answer = (state.get("answers") or {}).get("split") or {}
            split_text = str(split_answer.get("value") or "").lower()
            match = re.search(r"(\d+)\s*(узел|узл|компонент|част|детал|позиц)", split_text)
            if match:
                state["expected_children"] = int(match.group(1))
        snap["step"] = state.get("step") or "init"
        snap["chosen"] = list(state.get("chosen") or [])
        snap["expected_children"] = int(state.get("expected_children") or 0)
        snap["expand_touched"] = int(state.get("expand_touched") or 0)
        snap["expand_pause_at"] = int(state.get("expand_pause_at") or 0)

        before = snap["step"]
        for _ in range(20):
            moves = tick(snap)
            if not moves:
                break
        # шаг мог стать паузой прямо сейчас: отложенный ответ закрывает её без лишнего вызова
        key2 = self.PAUSE_KEYS.get(snap.get("step") or "")
        pending2 = state.get("pending_answer") or {}
        if (
            key2
            and pending2
            and pending2.get("value") is not None
            and str(pending2.get("call") or "") not in [str(x) for x in (state.get("answers_used") or [])]
        ):
            if key2 == "split":
                match2 = re.search(
                    r"(\d+)\s*(узел|узл|компонент|част|детал|позиц)", str(pending2.get("value") or "").lower()
                )
                if match2:
                    state["expected_children"] = int(match2.group(1))
            apply_answer(snap, key2, {"value": pending2.get("value"), "at": int(pending2.get("at") or 0)})
            state["answers"] = snap["answers"]
            state["answer_seen_at"] = int(pending2.get("at") or 0)
            if pending2.get("call"):
                state["answers_used"] = ([str(x) for x in (state.get("answers_used") or [])] + [str(pending2["call"])])[-50:]
            state.pop("pending_answer", None)
            if key2 == "expand":
                state["chosen"] = _pick_nodes(str(pending2.get("value") or ""), snap.get("nodes") or [])
                snap["chosen"] = list(state["chosen"])
            for _ in range(10):
                if not tick(snap):
                    break

        # узел с составом — сборка: у него должен быть свой маршрут (сборка, контроль).
        # Без маршрута это дефект данных, а не «производство»: подсказываем модели.
        state["warn_assembly"] = [
            n["id"]
            for n in (snap.get("nodes") or [])
            if n.get("has_children") and not int(n.get("route_ops") or 0)
        ]

        changed = snap["step"] != before or bool(moves)
        if changed:
            step_log = list(state.get("step_log") or [])
            step_log.append({"at": _now(), "from": before, "to": snap["step"], "tool": tool})
            state["step_log"] = step_log[-200:]
        state["step"] = snap["step"]
        state["budgets"] = dict(snap.get("budgets") or {})
        state["calls"] = list(snap.get("calls") or [])
        if changed:
            state["step_at"] = _now()
            if STEPS.get(snap["step"], {}).get("pause"):
                state["pause_since"] = _now()

        if changed or answers_found:
            await self._save_state(session, cid, state)

        # Инструмент, которым шаг и закрылся, не должен получать отказ: проверяем его
        # на шаге входа, а не только на том, куда курсор уже уехал.
        entry_allowed = tool in (STEPS.get(before, {}).get("allow") or [])
        if not is_allowed(snap, tool) and not entry_allowed:
            step_name = snap["step"]
            instruction = self._instruction(step_name, snap, state)
            return state, json.dumps(
                {
                    "error": f"шаг «{step_name}»: инструмент {tool} сейчас не разрешён",
                    "step": step_name,
                    "title": STEPS.get(step_name, {}).get("title", ""),
                    "allow": allowed_tools(snap),
                    "do": instruction.get("say"),
                    "call": instruction.get("call"),
                    "steps": instruction.get("steps") or [],
                    "forbid": instruction.get("forbid") or [],
                    "missing": instruction.get("missing"),
                    "hint": "делай по шагам; шаг переключается сам по состоянию",
                },
                ensure_ascii=False,
            )
        return state, None

    async def node_mark_gap(
        self,
        node: str,
        reason: str,
        sources: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Записать узел как пробел: получить объект негде. Пробел — законный результат, а не ошибка.

        :param node: id узла или его имя.
        :param reason: почему не получилось: «нет продавца в базе», «нет ГОСТа на материал».
        :param sources: что проверили — список компаний или документов через запятую.
        :return: JSON с узлом и текущим шагом
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            text_reason = (reason or "").strip()
            if len(text_reason) < 8:
                return json.dumps(
                    {"error": "нужна причина: без неё пробел неотличим от забытого узла"}, ensure_ascii=False
                )
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                # повторная отметка того же узла не должна стоить хода: пробел уже записан
                row0, _ = await self._node_lookup(session, cid, node)
                if (
                    row0 is not None
                    and str(row0.get("state") or "") == "gap"
                    and str(row0.get("note") or "").strip()
                ):
                    state0, _ = await self._load_state(session, cid)
                    return json.dumps(
                        {
                            "status": "gap",
                            "node": str(row0.get("id")),
                            "item": row0.get("item"),
                            "note": "уже отмечено: " + str(row0.get("note"))[:160],
                            "already": True,
                            **self._hint(state0 or {}),
                        },
                        ensure_ascii=False,
                    )
                state, gate_error = await self._enter(session, cid, "node_mark_gap")
                if gate_error:
                    return gate_error
                row, lookup_error = await self._node_lookup(session, cid, node)
                if row is None:
                    return json.dumps(
                        {"error": lookup_error or f"узел «{node}» не найден"}, ensure_ascii=False
                    )
                note = text_reason
                if (sources or "").strip():
                    note += f" (проверено: {sources.strip()})"
                await session.execute(
                    text(
                        "UPDATE chain_node SET state = 'gap', note = :note, updated_at = :now "
                        "WHERE chat_id = :cid AND id = :nid"
                    ),
                    {"note": note, "now": _now(), "cid": cid, "nid": row["id"]},
                )
                if state.get("step") == "expand_build":
                    state["expand_touched"] = _now()
                await self._save_state(session, cid, state)
                await session.commit()
            return json.dumps(
                {
                    "status": "gap",
                    "node": row["id"],
                    "note": note,
                    "step": state.get("step"),
                    "hint": "пробел закрывает шаг наравне с покупкой: иди дальше",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("node_mark_gap error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def state_init(
        self,
        mode: str = "",
        optimization_param: str = "",
        optimization_value: str = "",
        budget: int = 0,
        goal: str = "",
        reset: bool = False,
        chat_id: str = "",
        __chat_id__: str = None,
        __user__: dict = None,
    ) -> str:
        """
        Завести состояние цикла в начале работы: режим, параметр оптимизации, перечень деталей.

        Песочница общая: суб-агенты читают и пишут то же состояние и те же позиции, что и оркестратор.

        :param mode: "customer" (сторонний заказчик) или "participant" (участник цепочки). Пусто — если ещё неизвестно.
        :param optimization_param: По какому параметру оптимизируем цепочку: price, time или иной.
        :param optimization_value: Уточнение параметра, если нужно.
        :param budget: Лимит раундов. 0 — взять значение по умолчанию из настроек.
        :param goal: Цель работы одним предложением.
        :param reset: true — сознательно начать заново и стереть реестр. Без этого флага существующее состояние не перезаписывается.
        :return: JSON с новым состоянием
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                await self._write_ready(session)
                existing = (
                    await session.execute(
                        text("SELECT state, version FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).first()
            if existing and not reset:
                old = existing[0] if isinstance(existing[0], dict) else json.loads(existing[0] or "{}")
                nodes = 0
                try:
                    async with get_async_db() as session:
                        nodes = (
                            await session.execute(
                                text("SELECT COUNT(*) FROM chain_node WHERE chat_id = :cid"), {"cid": cid}
                            )
                        ).scalar() or 0
                except Exception:
                    nodes = 0
                return json.dumps(
                    {
                        "error": "состояние уже заведено — state_init не перезаписывает реестр",
                        "hint": "продолжай работу: state_get и nodes_get, изменения через node_add, node_set, "
                        "node_mark_gap, offer_save. "
                        "Начать заново можно только с reset=true — это сотрёт состояние и дерево",
                        "version": existing[1],
                        "tree_nodes": int(nodes),
                        "cycle": old.get("cycle"),
                        # модель уже потеряла место: отдаём полный хвост, а не только счётчики
                        **self._hint(old),
                    },
                    ensure_ascii=False,
                )
            # сознательный сброс: чистим и дерево, иначе состояние и граф разойдутся
            if existing and reset:
                async with get_async_db() as session:
                    for stmt in (
                        "DELETE FROM chain_node WHERE chat_id = :cid",
                        "DELETE FROM chain_offer WHERE chat_id = :cid",
                        "DELETE FROM chain_candidate WHERE chat_id = :cid",
                    ):
                        try:
                            await session.execute(text(stmt), {"cid": cid})
                        except Exception:
                            pass
                    await session.commit()
            state = json.loads(json.dumps(DEFAULT_STATE))
            state["round"] = {
                "number": 0,
                "budget": int(budget or self.valves.DEFAULT_ROUND_BUDGET),
                "goal": goal or "",
                "status": "open",
            }
            state["mode"] = mode or None
            state["optimization"] = {"param": optimization_param or None, "value": optimization_value or None}
            # ответы, прозвучавшие до начала работы, к новым паузам не относятся:
            # помечаем их принятыми, чтобы пауза ждала свежий ответ
            try:
                async with get_async_db() as _s:
                    _old = await self._answer_from_chat(_s, cid)
                state["answers_used"] = [str(x["call_id"]) for x in _old][-50:]
            except Exception:
                state["answers_used"] = []
            state["answer_seen_at"] = _now()
            problems = _validate(state)
            if problems:
                return json.dumps({"error": "состояние не прошло проверку", "problems": problems}, ensure_ascii=False)

            now = _now()
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "state_init")
                if gate_error and not reset:
                    return gate_error
                await session.execute(
                    text(
                        "INSERT INTO chain_state (chat_id, state, version, created_at, updated_at) "
                        "VALUES (:cid, :state, 1, :now, :now) "
                        "ON CONFLICT(chat_id) DO UPDATE SET state = :state, version = chain_state.version + 1, updated_at = :now"
                    ),
                    {"cid": cid, "state": json.dumps(state, ensure_ascii=False), "now": now},
                )
                await session.commit()
                version = (
                    await session.execute(
                        text("SELECT version FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).scalar()
            return json.dumps(
                {"chat_id": cid, "version": version, "state": state, "summary": _summary(state), **self._hint(state)},
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("state_init error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def state_update(
        self,
        patch: str,
        expected_version: int = 0,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        ОТКЛЮЧЁН. Прямая правка состояния запрещена: инструмент всегда возвращает отказ, не вызывай его.

        Состояние меняют только доменные инструменты: nodes_init, node_add, node_set, node_mark_gap,
        offer_save, cycle_start/accept/reject. Шаг автомата вычисляется кодом из данных.

        :param patch: оставлен для совместимости, игнорируется.
        :param expected_version: оставлен для совместимости, игнорируется.
        :return: JSON с отказом и указанием, какие инструменты использовать
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            # состояние меняется только доменными инструментами: node_add, node_set, offer_save, cycle_*
            return json.dumps(
                {
                    "error": "state_update отключён",
                    "hint": "состояние правят только доменные инструменты: nodes_init, node_add, node_set, "
                    "node_mark_gap, offer_save, cycle_start/accept/reject. Прямая запись обходит шаги",
                },
                ensure_ascii=False,
            )
            changes = _json(patch, None)
            if not isinstance(changes, dict):
                return json.dumps({"error": "'patch' должен быть JSON-объектом"}, ensure_ascii=False)
            # управляющие поля automata модели не принадлежат: их меняет только код
            control = {
                "step", "step_at", "pause_since", "answers", "budgets", "calls",
                "cycle_starts", "answer_seen_at", "expected_children", "chosen",
            }
            blocked = sorted(control & set(changes))
            if blocked:
                return json.dumps(
                    {
                        "error": "эти поля менять нельзя",
                        "fields": blocked,
                        "hint": "шаг и его служебные поля вычисляются автоматически; меняй данные цепочки — узлы, "
                        "предложения, маршруты, расчёты",
                    },
                    ensure_ascii=False,
                )

            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                row = (
                    await session.execute(
                        text("SELECT state, version FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).first()
                if not row:
                    return json.dumps(
                        {"error": "состояние не заведено: сначала state_init"}, ensure_ascii=False
                    )
                state = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                version = row[1]
                if expected_version and int(expected_version) != int(version):
                    return json.dumps(
                        {
                            "error": "версия изменилась другим обновлением",
                            "expected": expected_version,
                            "current": version,
                            "state": state,
                        },
                        ensure_ascii=False,
                    )

                merged = _merge(json.loads(json.dumps(state)), changes)
                problems = _validate(merged)
                if problems:
                    return json.dumps(
                        {"error": "изменения не прошли проверку", "problems": problems, "state": state},
                        ensure_ascii=False,
                    )

                await session.execute(
                    text(
                        "UPDATE chain_state SET state = :state, version = version + 1, updated_at = :now "
                        "WHERE chat_id = :cid"
                    ),
                    {"cid": cid, "state": json.dumps(merged, ensure_ascii=False), "now": _now()},
                )
                await session.commit()
                new_version = (
                    await session.execute(
                        text("SELECT version FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).scalar()
            return json.dumps(
                {"chat_id": cid, "version": new_version, "state": merged, "summary": _summary(merged)},
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("state_update error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def part_save(
        self,
        name: str,
        content: str,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Сохранить длинный отчёт по детали отдельно от состояния. Сюда складывать отчёты суб-агентов, чтобы не тащить их через контекст.

        Песочница общая: отчёт, сохранённый суб-агентом, читает и оркестратор, и верификатор.

        :param name: Имя позиции, например "Фланец" или "отчёт-аналитика-Фланец".
        :param content: Текст отчёта целиком.
        :return: JSON со статусом
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            raw_cid = self._chat(chat_id, __chat_id__)
            cid = await self._root_chat(raw_cid)
            name = (name or "").strip()
            if not name:
                return json.dumps({"error": "нужно имя позиции"}, ensure_ascii=False)
            if "вердикт" in name.lower() or "верификатор" in name.lower():
                # вердикт имеет право писать только суб-агент, иначе это самопроверка
                is_sub = False
                try:
                    from open_webui.internal.db import get_async_db as _gdb

                    async with _gdb() as _session:
                        row = (
                            await _session.execute(
                                text("SELECT meta FROM chat WHERE id = :cid"), {"cid": raw_cid}
                            )
                        ).first()
                        if row and row[0]:
                            meta = row[0] if isinstance(row[0], dict) else json.loads(row[0] or "{}")
                            is_sub = isinstance(meta, dict) and meta.get("internal") is True
                except Exception:
                    is_sub = False
                if not is_sub:
                    return json.dumps(
                        {
                            "error": "вердикт может записать только суб-агент-верификатор",
                            "hint": "породи верификатора через delegate_task с background=false, передай ему задание "
                            "и попроси сохранить отчёт через part_save под именем «вердикт-<вид цикла>». "
                            "Свой вердикт вместо его отчёта — самопроверка, она запрещена",
                        },
                        ensure_ascii=False,
                    )
            text_content = content or ""
            if len(text_content) > self.valves.MAX_PART_CHARS:
                return json.dumps(
                    {"error": f"текст длиннее предела {self.valves.MAX_PART_CHARS} знаков"}, ensure_ascii=False
                )
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "part_save")
                if gate_error:
                    return gate_error
                await session.execute(
                    text(
                        "INSERT INTO chain_part (chat_id, name, content, updated_at) VALUES (:cid, :name, :content, :now) "
                        "ON CONFLICT(chat_id, name) DO UPDATE SET content = :content, updated_at = :now"
                    ),
                    {"cid": cid, "name": name, "content": text_content, "now": _now()},
                )
                await session.commit()
            return json.dumps(
                {"status": "saved", "chat_id": cid, "name": name, "chars": len(text_content)},
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("part_save error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def part_get(
        self,
        name: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Прочитать отчёт по позиции или список сохранённых позиций.

        Песочница общая: доступны позиции, сохранённые оркестратором и другими суб-агентами.

        :param name: Имя позиции. Пусто — вернётся список имён с длиной текста.
        :return: JSON с отчётом либо со списком позиций
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps({"chat_id": cid, "count": 0, "items": []}, ensure_ascii=False)
                if (name or "").strip():
                    row = (
                        await session.execute(
                            text(
                                "SELECT content, updated_at FROM chain_part WHERE chat_id = :cid AND name = :name"
                            ),
                            {"cid": cid, "name": name.strip()},
                        )
                    ).first()
                    if not row:
                        return json.dumps({"error": f"позиция '{name}' не найдена"}, ensure_ascii=False)
                    return json.dumps(
                        {"chat_id": cid, "name": name.strip(), "updated_at": row[1], "content": row[0]},
                        ensure_ascii=False,
                    )
                rows = (
                    await session.execute(
                        text(
                            "SELECT name, length(content), updated_at FROM chain_part WHERE chat_id = :cid ORDER BY name"
                        ),
                        {"cid": cid},
                    )
                ).all()
            return json.dumps(
                {
                    "chat_id": cid,
                    "count": len(rows),
                    "items": [{"name": r[0], "chars": r[1], "updated_at": r[2]} for r in rows],
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("part_get error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def candidates_save(
        self,
        operation: str,
        candidates: str,
        operation_type: str = "",
        node_id: str = "",
        note: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Сохранить производителей, способных выполнить операцию. Это отдельная таблица «операция × кандидаты» — из неё потом строится оптимальная цепочка, в состояние она не помещается.

        :param operation: Номер или ключ операции как в состоянии: «005» или «015 Термическая».
        :param candidates: JSON-массив. Поля записи: enterprise (обязательно), city, basis, matched_by (какие оси совпали: operation, equipment, material, size, accuracy), limits_ok (true|false|null), limits_note, cost_rub, time_days, price_unit, rate_rub, rate_rub_hour, hours_est, source.
        :param operation_type: Вид операции — свободная строка, придуманная под конкретную операцию (токарная, фрезерная, аддитивная печать, лазерная резка…). Служит только для группировки при подборе.
        :param note: Пометка: кого искали и чем ограничены.
        :return: JSON со статусом и числом записанных кандидатов
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            op = (operation or "").strip()
            # модель иногда приписывает к операции хвост вида «-н9»: убираем, иначе расчёт её не найдёт
            op = re.sub(r"\s*[-–—]\s*(н|n)\d+\s*$", "", op).strip()
            if not op:
                return json.dumps({"error": "нужен номер или ключ операции"}, ensure_ascii=False)
            data = _json(candidates, None)
            if not isinstance(data, list):
                return json.dumps(
                    {"error": "candidates должен быть JSON-массивом объектов"}, ensure_ascii=False
                )
            clean: list[dict] = []
            skipped_gaps: list[str] = []
            for item in data:
                if not isinstance(item, dict):
                    continue
                enterprise = str(item.get("enterprise") or "").strip()
                if not enterprise:
                    continue
                # «Пробел: предприятие не найдено» — это не кандидат, а пробел операции
                low = enterprise.lower()
                if low.startswith(("пробел", "нет данных", "не найдено", "none", "—", "-", "n/a")) or low in ("нет",):
                    skipped_gaps.append(enterprise)
                    continue
                mb = item.get("matched_by")
                if isinstance(mb, str):
                    mb = [x.strip() for x in mb.split(",") if x.strip()]
                clean.append(
                    {
                        "enterprise": enterprise,
                        "city": str(item.get("city") or "").strip(),
                        "basis": str(item.get("basis") or "").strip(),
                        "matched_by": mb if isinstance(mb, list) else [],
                        "limits_ok": item.get("limits_ok"),
                        "limits_note": str(item.get("limits_note") or "").strip(),
                        "cost_rub": item.get("cost_rub"),
                        "time_days": item.get("time_days"),
                        "price_note": str(item.get("price_note") or "").strip(),
                        "price_unit": str(item.get("price_unit") or "").strip(),
                        "rate_rub": item.get("rate_rub"),
                        "rate_rub_hour": item.get("rate_rub_hour"),
                        "hours_est": item.get("hours_est"),
                        "min_order_rub": item.get("min_order_rub"),
                        "source": str(item.get("source") or "").strip(),
                        "part": str(item.get("part") or "").strip(),
                    }
                )
            if not clean:
                if not data:
                    # пустой подбор — законное «нет кандидатов», а не ошибка ввода:
                    # модель не должна ходить по кругу, повторяя пустой массив
                    return json.dumps(
                        {
                            "status": "empty",
                            "operation": op,
                            "hint": "кандидатов нет — это пробел операции: закрой узел пробелом "
                            "(node_set state=gap с причиной и источниками) или поищи подрядчика по базе",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "error": "ни одного кандидата с полем enterprise — запись не сделана",
                        "skipped": skipped_gaps,
                        "hint": "пустой подбор — это пробел операции: опиши его в узле или в состоянии, "
                        "а не строкой «пробел» в таблице кандидатов",
                    },
                    ensure_ascii=False,
                )
            # предупреждения о ценах: расчёт читает числа, а не прозу
            warnings = []
            for item in clean:
                raw = item.get("cost_rub")
                rate = _num_or_none(item.get("rate_rub_hour"))
                hours = _num_or_none(item.get("hours_est"))
                if raw not in (None, "") and _num_from_text(raw) is None:
                    warnings.append(
                        f'{item.get("enterprise")}: цена операции не читается как число — '
                        "пиши cost_rub числом (₽ за штуку) или rate_rub_hour + hours_est"
                    )
                elif isinstance(raw, str) and _is_rate_text(raw):
                    warnings.append(
                        f'{item.get("enterprise")}: в cost_rub ставка за час — '
                        "расчёт ждёт цену операции; перенеси ставку в rate_rub_hour и дай hours_est"
                    )
                if rate is not None and hours is None:
                    warnings.append(
                        f'{item.get("enterprise")}: ставка без оценки времени — цена операции не посчитается, '
                        "добавь hours_est"
                    )
            warnings = list(dict.fromkeys(warnings))[:6]
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "candidates_save")
                if gate_error:
                    return gate_error
                payload = json.dumps(clean, ensure_ascii=False)
                await session.execute(
                    text(
                        "INSERT INTO chain_candidate (chat_id, node_id, operation, operation_type, candidates, note, updated_at) "
                        "VALUES (:cid, :nid, :op, :ot, :cand, :note, :now) "
                        "ON CONFLICT(chat_id, node_id, operation) DO UPDATE SET operation_type = :ot, "
                        "candidates = :cand, note = :note, updated_at = :now"
                    ),
                    {
                        "cid": cid,
                        "nid": (node_id or "").strip(),
                        "op": op,
                        "ot": (operation_type or "").strip(),
                        "cand": payload,
                        "note": (note or "").strip(),
                        "now": _now(),
                    },
                )
                await session.commit()
            return json.dumps(
                {
                    "status": "saved",
                    "chat_id": cid,
                    "node": (node_id or "").strip(),
                    "operation": op,
                    "candidates": len(clean),
                    **({"skipped_as_gap": skipped_gaps} if skipped_gaps else {}),
                    **({"warnings": warnings} if warnings else {}),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("candidates_save error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def candidates_get(
        self,
        operation: str = "",
        node_id: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Прочитать кандидатов: по одной операции или всю таблицу сразу.

        Без параметра возвращает все операции с кандидатами, сводку по видам операций и список операций из состояния, под которые никого не нашлось.

        :param operation: Номер или ключ операции. Пусто — вся таблица.
        :return: JSON с кандидатами и сводкой
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            op = (operation or "").strip()
            async with get_async_db() as session:
                has_table = (
                    await session.execute(
                        text(
                            "SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name='chain_candidate'"
                        )
                    )
                ).first()
                if has_table is None:
                    return json.dumps(
                        {
                            "chat_id": cid,
                            "operations_with_candidates": 0,
                            "items": [],
                            "note": "таблица кандидатов ещё не создана — запиши первого кандидата через candidates_save",
                        },
                        ensure_ascii=False,
                    )
                columns = {
                    str(col[1])
                    for col in (await session.execute(text("PRAGMA table_info(chain_candidate)"))).all()
                }
                has_node = "node_id" in columns
                node_filter = " AND (:nid = '' OR node_id = :nid)" if has_node else ""
                node_column = "node_id" if has_node else "'' AS node_id"
                if op:
                    row = (
                        await session.execute(
                            text(
                                "SELECT operation, operation_type, candidates, note, updated_at "
                                "FROM chain_candidate WHERE chat_id = :cid AND operation = :op"
                                + node_filter
                                + " ORDER BY " + ("node_id" if has_node else "operation")
                            ),
                            {"cid": cid, "op": op, "nid": (node_id or "").strip()},
                        )
                    ).first()
                    if not row:
                        return json.dumps(
                            {"chat_id": cid, "operation": op, "exists": False, "candidates": []},
                            ensure_ascii=False,
                        )
                    cands = row[2] if isinstance(row[2], list) else json.loads(row[2] or "[]")
                    return json.dumps(
                        {
                            "chat_id": cid,
                            "operation": row[0],
                            "operation_type": row[1],
                            "exists": True,
                            "candidates": cands,
                            "note": row[3],
                        },
                        ensure_ascii=False,
                    )

                rows = (
                    await session.execute(
                        text(
                            "SELECT operation, operation_type, candidates, note, "
                            + node_column
                            + " FROM chain_candidate WHERE chat_id = :cid"
                            + node_filter
                            + " ORDER BY " + ("node_id, " if has_node else "") + "operation"
                        ),
                        {"cid": cid, "nid": (node_id or "").strip()},
                    )
                ).fetchall()
                state_row = (
                    await session.execute(
                        text("SELECT state FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).first()

            items, by_type = [], {}
            have: set[str] = set()
            for op_name, op_type, cands, note, node_ref in rows:
                if not isinstance(cands, list):
                    cands = json.loads(cands or "[]")
                have.add(str(op_name).strip())
                items.append(
                    {
                        "node": node_ref,
                        "operation": op_name,
                        "operation_type": op_type,
                        "candidates": cands,
                        "note": note,
                    }
                )
                key = (op_type or "не указан").strip().lower()
                by_type[key] = by_type.get(key, 0) + 1

            without: list[str] = []
            if state_row:
                state = state_row[0] if isinstance(state_row[0], dict) else json.loads(state_row[0] or "{}")
                for o in state.get("operations") or []:
                    if not isinstance(o, dict):
                        continue
                    num = str(o.get("number") or o.get("name") or "").strip()
                    if num and num not in have:
                        without.append(f"{num} {o.get('name') or ''}".strip())

            return json.dumps(
                {
                    "chat_id": cid,
                    "operations_with_candidates": len(items),
                    "by_type": by_type,
                    "operations_without_candidates": without,
                    "items": items,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("candidates_get error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def sandbox_grep(
        self,
        pattern: str,
        scope: str = "all",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Поиск по состоянию и отчётам. Например: в каких деталях не определён материал, у каких операций нет подрядчика.

        :param pattern: Строка или простой шаблон (например "НЕ ОПРЕДЕЛЁН" или "нет подрядчика").
        :param scope: "all", "state" или "parts".
        :return: JSON со совпадениями и контекстом
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            needle = (pattern or "").strip().lower()
            if not needle:
                return json.dumps({"error": "нужен шаблон поиска"}, ensure_ascii=False)
            scope = (scope or "all").lower()
            hits = []

            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps({"chat_id": cid, "pattern": pattern, "hits": [], "count": 0}, ensure_ascii=False)
                if scope in ("all", "state"):
                    row = (
                        await session.execute(
                            text("SELECT state FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                        )
                    ).first()
                    if row:
                        state = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                        for section in LIST_KEYS:
                            for item in state.get(section) or []:
                                blob = json.dumps(item, ensure_ascii=False)
                                if needle in blob.lower():
                                    hits.append({"where": f"state.{section}", "item": item})
                if scope in ("all", "parts"):
                    rows = (
                        await session.execute(
                            text("SELECT name, content FROM chain_part WHERE chat_id = :cid"), {"cid": cid}
                        )
                    ).all()
                    for name, content in rows:
                        lowered = (content or "").lower()
                        start = 0
                        in_file = []
                        while True:
                            index = lowered.find(needle, start)
                            if index < 0:
                                break
                            fragment = content[max(0, index - 60) : index + 120]
                            in_file.append(fragment.replace("\n", " "))
                            start = index + len(needle)
                            if len(in_file) >= 3:
                                break
                        if in_file:
                            hits.append({"where": f"part:{name}", "fragments": in_file})
            return json.dumps({"chat_id": cid, "pattern": pattern, "hits": hits, "count": len(hits)}, ensure_ascii=False)
        except Exception as e:
            log.exception("sandbox_grep error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    # --- дерево цепочки: узлы ------------------------------------------------

    async def _node_columns(self, session) -> set:
        """Какие колонки уже есть у chain_node: старые базы живут без verified/weight_kg."""
        try:
            rows = (await session.execute(text("PRAGMA table_info(chain_node)"))).all()
            return {str(r[1]) for r in rows}
        except Exception:
            return set()

    async def _tree_payload(self, session, cid) -> Optional[dict]:
        cols = await self._node_columns(session)
        extra = ""
        if "verified" in cols:
            extra += ", verified"
        else:
            extra += ", 0 AS verified"
        if "weight_kg" in cols:
            extra += ", weight_kg"
        else:
            extra += ", NULL AS weight_kg"
        rows = (
            await session.execute(
                text(
                    "SELECT id, parent_id, item, qty, unit, kind, state, route, note, ord, collapsed, updated_at"
                    + extra
                    + " FROM chain_node WHERE chat_id = :cid"
                ),
                {"cid": cid},
            )
        ).mappings().all()
        if not rows:
            return None
        roots = _tree_rows([dict(r) for r in rows])
        offers = (
            await session.execute(
                text(
                    "SELECT node_id, company, city, price_rub, price_unit, lead_days, terms, basis "
                    "FROM chain_offer WHERE chat_id = :cid ORDER BY price_rub"
                ),
                {"cid": cid},
            )
        ).mappings().all()
        by_node: dict = {}
        for offer in offers:
            by_node.setdefault(offer["node_id"], []).append(dict(offer))

        def attach(node):
            node["offers"] = by_node.get(node["id"], [])
            for child in node["children"]:
                attach(child)

        for root in roots:
            attach(root)
        flat = _tree_flat(roots)
        return {"roots": roots, "flat": flat, "counts": _tree_counts(flat), "text": _tree_text(roots)}

    async def _node_rows(self, session, cid) -> list:
        cols = await self._node_columns(session)
        extra = (", verified" if "verified" in cols else ", 0 AS verified") + (
            ", weight_kg" if "weight_kg" in cols else ", NULL AS weight_kg"
        )
        rows = (
            await session.execute(
                text(
                    "SELECT id, parent_id, item, qty, unit, kind, state, route, note, ord, collapsed, updated_at"
                    + extra
                    + " FROM chain_node WHERE chat_id = :cid"
                ),
                {"cid": cid},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def _node_lookup(self, session, cid, ref: str):
        """Узел по id или по названию, если оно в дереве одно."""
        ref = (ref or "").strip()
        if not ref:
            return None, "не указан узел (нужен id или название)"
        data = await self._node_rows(session, cid)
        if not data:
            return None, "дерево не заведено: сначала nodes_init"
        for row in data:
            if str(row["id"]) == ref:
                return row, None
        # путь вида «Изделие / Пропеллер / Гранулят АБС»: берём последний сегмент
        # (модель часто присылает путь вместо id)
        if "/" in ref:
            tail = ref.split("/")[-1].strip()
            by_path = [
                row for row in data
                if str(row["item"]).strip().lower() == tail.lower()
            ]
            if len(by_path) == 1:
                return by_path[0], None
            if len(by_path) > 1:
                full = [
                    row for row in by_path
                    if str(row.get("item") or "").strip().lower() == tail.lower()
                    and self._node_path(data, row["id"]).lower() == ref.lower()
                ]
                if len(full) == 1:
                    return full[0], None
                ref = tail
        hits = [row for row in data if str(row["item"]).strip().lower() == ref.lower()]
        if not hits:
            squash = " ".join(ref.lower().split())
            hits = [row for row in data if " ".join(str(row["item"]).strip().lower().split()) == squash]
        if len(hits) == 1:
            return hits[0], None
        if len(hits) > 1:
            names = [f"{self._node_path(data, r['id'])} [{r['id']}]" for r in hits]
            return None, "несколько узлов с таким названием — укажи id: " + "; ".join(names)
        return None, f"узел не найден: {ref}. Есть в дереве: " + ", ".join(
            f"{r['id']} {str(r['item'])[:24]}" for r in data[:12]
        )

    @staticmethod
    def _node_path(data, node_id) -> str:
        by_id = {str(r["id"]): r for r in data}
        parts, cur, guard = [], by_id.get(str(node_id)), 0
        while cur is not None and guard < 20:
            parts.append(str(cur["item"]))
            cur = by_id.get(str(cur.get("parent_id") or ""))
            guard += 1
        return " / ".join(reversed(parts))

    async def _node_next_id(self, session, cid) -> str:
        used = {
            str(row[0])
            for row in (await session.execute(text("SELECT id FROM chain_node WHERE chat_id = :cid"), {"cid": cid})).all()
        }
        index = 1
        while f"n{index}" in used:
            index += 1
        return f"n{index}"

    async def nodes_init(
        self,
        item: str,
        qty: float = 1,
        unit: str = "шт",
        kind: str = "product",
        reset: bool = False,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Завести дерево цепочки: корневой узел — изделие, которое надо получить. Дальше узлы добавляются через node_add.

        :param item: Название изделия, например «Стул».
        :param qty: Сколько изделий нужно.
        :param unit: Единица: шт, кг, м.
        :param kind: Вид узла: product (изделие), assembly (сборочная единица), part (деталь), material (материал).
        :param reset: true — снести существующее дерево и начать заново.
        :return: JSON с деревом и текстовой схемой
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            item = (item or "").strip()
            if not item:
                return json.dumps({"error": "нужно название изделия"}, ensure_ascii=False)
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "nodes_init")
                if gate_error:
                    return gate_error
                # дерево без состояния — половина работы: циклы и расчёт потом не заводятся
                has_state = (
                    await session.execute(
                        text("SELECT 1 FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).first()
                if not has_state:
                    fresh = json.loads(json.dumps(DEFAULT_STATE))
                    fresh["round"] = {
                        "number": 0,
                        "budget": int(self.valves.DEFAULT_ROUND_BUDGET),
                        "goal": "",
                        "status": "open",
                    }
                    await session.execute(
                        text(
                            "INSERT INTO chain_state (chat_id, state, version, created_at, updated_at) "
                            "VALUES (:cid, :state, 1, :now, :now)"
                        ),
                        {"cid": cid, "state": json.dumps(fresh, ensure_ascii=False), "now": _now()},
                    )
                    await session.commit()
                existing = await self._node_rows(session, cid)
                if existing and not reset:
                    tree = await self._tree_payload(session, cid)
                    return json.dumps(
                        {
                            "error": "дерево уже заведено",
                            "hint": "добавляй узлы через node_add или перезаведи с reset=true",
                            "tree_text": tree.get("text") if tree else "",
                        },
                        ensure_ascii=False,
                    )
                wiped = {"nodes": 0, "offers": 0}
                if existing:
                    wiped["nodes"] = len(existing)
                    try:
                        wiped["offers"] = int(
                            (
                                await session.execute(
                                    text("SELECT COUNT(*) FROM chain_offer WHERE chat_id = :cid"), {"cid": cid}
                                )
                            ).scalar()
                            or 0
                        )
                    except Exception:
                        wiped["offers"] = 0
                    await session.execute(text("DELETE FROM chain_node WHERE chat_id = :cid"), {"cid": cid})
                    await session.execute(text("DELETE FROM chain_offer WHERE chat_id = :cid"), {"cid": cid})
                now = _now()
                await session.execute(
                    text(
                        "INSERT INTO chain_node (chat_id, id, parent_id, item, qty, unit, kind, state, route, note, ord, collapsed, created_at, updated_at) "
                        "VALUES (:cid, 'n1', '', :item, :qty, :unit, :kind, 'open', '[]', '', 0, 0, :now, :now)"
                    ),
                    {
                        "cid": cid,
                        "item": item,
                        "qty": _qty(qty),
                        "unit": (unit or "шт").strip(),
                        "kind": kind if kind in NODE_KINDS else "product",
                        "now": now,
                    },
                )
                await session.commit()
                tree = await self._tree_payload(session, cid)
            payload = {
                "status": "created",
                "chat_id": cid,
                "root": "n1",
                "tree_text": tree.get("text") if tree else "",
                "counts": tree.get("counts") if tree else {},
                "next": "покажи схему: generate_chain_diagram, затем chain_next",
            }
            if wiped["nodes"] or wiped["offers"]:
                payload["warning"] = (
                    f"дерево перезаведено: стёрто узлов {wiped['nodes']}, предложений {wiped['offers']}. "
                    "Это необратимо — работай без reset, если не собирался начинать заново"
                )
            return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("nodes_init error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def node_add(
        self,
        parent: str,
        item: str,
        qty: float = 1,
        state: str = "open",
        kind: str = "part",
        route: str = "",
        note: str = "",
        weight_kg: float = 0,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Добавить узел под родителя: сборочную единицу, деталь или материал.

        :param parent: Родитель — id узла (n1) или название, если оно в дереве одно.
        :param item: Название объекта, например «Ножка».
        :param qty: Сколько нужно на родителя (для стула: ножек 4).
        :param state: open (не раскрыто), buy (куплено), make (производим), gap (пробел: купить негде).
        :param kind: assembly, part или material.
        :param route: Для state=make — JSON-массив операций маршрута: [{"name":"Токарная","type":"токарная","equipment":"16К20","basis":"ГОСТ 4543-71","requirements":{"it":"IT10","ra":"Ra 6,3"}}]
        :param note: Пометка по узлу.
        :param weight_kg: Масса одной штуки в килограммах. Нужна для цены «за кг» и для проверки габаритных ограничений. Оценку помечай в note словом «оценка».
        :return: JSON с новым узлом, деревом и текстовой схемой
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            item = (item or "").strip()
            if not item:
                return json.dumps({"error": "нужно название узла"}, ensure_ascii=False)
            state = (state or "open").strip().lower()
            if state not in NODE_STATES:
                return json.dumps(
                    {"error": "'state' — одно из: " + ", ".join(NODE_STATES)}, ensure_ascii=False
                )
            if float(qty or 0) <= 0:
                return json.dumps(
                    {"error": "количество должно быть больше нуля", "hint": "qty — сколько нужно единиц"},
                    ensure_ascii=False,
                )
            if re.search(r"[A-Za-z]", item):
                return json.dumps(
                    {
                        "error": "в названии узла латиница",
                        "hint": "пиши русскими буквами: «Заклёпка», «Фланец», а не «Zaklepka»",
                    },
                    ensure_ascii=False,
                )

            kind = (kind or "part").strip().lower()
            if kind not in NODE_KINDS:
                kind = "part"
            ops = _json(route, []) if route else []
            if not isinstance(ops, list):
                return json.dumps({"error": "'route' должен быть JSON-массивом операций"}, ensure_ascii=False)
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                st_dict, gate_error = await self._enter(session, cid, "node_add")
                if gate_error:
                    return gate_error
                row, err = await self._node_lookup(session, cid, parent)
                if err:
                    return json.dumps({"error": err}, ensure_ascii=False)
                assert row is not None
                if str(row.get("state") or "") == "gap":
                    # узел, у которого появился состав, больше не «купить негде»: он собирается
                    await session.execute(
                        text(
                            "UPDATE chain_node SET state = 'make', note = :note, updated_at = :now "
                            "WHERE chat_id = :cid AND id = :nid"
                        ),
                        {
                            "note": ("собираем из состава" if not (row.get("note") or "").strip()
                                     else str(row.get("note")).strip() + " · собираем из состава"),
                            "now": _now(),
                            "cid": cid,
                            "nid": row["id"],
                        },
                    )
                    await session.commit()
                siblings = await self._node_rows(session, cid)
                # идемпотентность: тот же объект у того же родителя не дублируется
                for sib in siblings:
                    same_parent = str(sib.get("parent_id") or "") == str(row["id"])
                    same_name = str(sib.get("item") or "").strip().lower() == item.lower()
                    if same_parent and same_name:
                        dup_tree = await self._tree_payload(session, cid)
                        return json.dumps(
                            {
                                "status": "exists",
                                "node_id": sib["id"],
                                "item": sib["item"],
                                "hint": "узел с таким названием уже есть у этого родителя — меняй его через node_set, "
                                "а не добавляй заново",
                                "counts": dup_tree.get("counts") if dup_tree else {},
                                "tree_text": dup_tree.get("text") if dup_tree else "",
                            },
                            ensure_ascii=False,
                        )
                ord_value = 0
                for sib in siblings:
                    if str(sib.get("parent_id") or "") == str(row["id"]):
                        ord_value = max(ord_value, int(sib.get("ord") or 0) + 1)
                new_id = await self._node_next_id(session, cid)
                now = _now()
                await session.execute(
                    text(
                        "INSERT INTO chain_node (chat_id, id, parent_id, item, qty, unit, kind, state, route, note, ord, collapsed, verified, weight_kg, created_at, updated_at) "
                        "VALUES (:cid, :id, :pid, :item, :qty, 'шт', :kind, :state, :route, :note, :ord, 0, 0, :weight, :now, :now)"
                    ),
                    {
                        "cid": cid,
                        "id": new_id,
                        "pid": str(row["id"]),
                        "item": item,
                        "qty": _qty(qty),
                        "kind": kind,
                        "state": state,
                        "route": json.dumps(ops, ensure_ascii=False),
                        "note": (note or "").strip(),
                        "ord": ord_value,
                        "weight": (_qty(weight_kg) if str(weight_kg).strip() not in ("", "0", "None") else None),
                        "now": now,
                    },
                )
                await session.commit()
                tree = await self._tree_payload(session, cid)
            tree = tree or {"flat": [], "counts": {}, "text": ""}
            node = next((n for n in tree.get("flat") or [] if n["id"] == new_id), {})
            payload = {
                "status": "added", **self._hint(st_dict),
                "node": node,
                "counts": tree.get("counts"),
                "tree_text": tree.get("text"),
            }
            if state == "make" and not ops:
                payload["warning"] = "узел «производим» без маршрута: добавь операции через node_set(route=...)"
            return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("node_add error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def node_set(
        self,
        node: str,
        state: str = "",
        qty=None,
        route: str = "",
        note: str = "",
        item: str = "",
        weight_kg=None,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Изменить узел: состояние (куплено / производим / пробел), количество, маршрут, пометку.

        :param node: id узла или его название.
        :param state: open, buy, make или gap.
        :param qty: Новое количество. Не передавать, если не меняется.
        :param route: JSON-массив операций маршрута (для state=make).
        :param note: Пометка.
        :param item: Переименовать узел.
        :param weight_kg: Масса одной штуки, кг.
        :param verified: Не используется: признак проверки ставится только через cycle_accept по отчёту верификатора.
        :return: JSON с обновлённым узлом и деревом
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            if state == "gap" and not (note or "").strip():
                return json.dumps(
                    {
                        "error": "пробел оформляется только через node_mark_gap",
                        "hint": "node_mark_gap(node, reason, sources) — причина и проверенные источники обязательны",
                    },
                    ensure_ascii=False,
                )

            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                st_dict, gate_error = await self._enter(session, cid, "node_set")
                if gate_error:
                    return gate_error
                row, err = await self._node_lookup(session, cid, node)
                if err:
                    return json.dumps({"error": err}, ensure_ascii=False)
                assert row is not None
                fields, params = [], {"cid": cid, "id": str(row["id"]), "now": _now()}
                if state:
                    state = state.strip().lower()
                    if state not in NODE_STATES:
                        return json.dumps(
                            {"error": "'state' — одно из: " + ", ".join(NODE_STATES)}, ensure_ascii=False
                        )
                    if state == "make":
                        st_row = (
                            await session.execute(
                                text("SELECT state FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                            )
                        ).first()
                        current = {}
                        if st_row:
                            current = st_row[0] if isinstance(st_row[0], dict) else json.loads(st_row[0] or "{}")
                        cyc = cycle_for(current, "expand", str(row["id"]))
                        if not (cyc.get("status") == "open"):
                            return json.dumps(
                                {
                                    "error": "нельзя пометить узел «производим» без открытого цикла раскрытия",
                                    "hint": "сначала cycle_start(kind=\"expand\", node=\"" + str(row["id"]) + "\"), затем маршрут, кандидаты и верификатор",
                                    "node": str(row["id"]),
                                },
                                ensure_ascii=False,
                            )
                    fields.append("state = :state")
                    params["state"] = state
                if qty is not None and str(qty) != "":
                    fields.append("qty = :qty")
                    params["qty"] = _qty(qty)
                if route and str(route).strip():
                    ops = _json(route, None)
                    if not isinstance(ops, list):
                        return json.dumps({"error": "'route' должен быть JSON-массивом"}, ensure_ascii=False)
                    fields.append("route = :route")
                    params["route"] = json.dumps(ops, ensure_ascii=False)
                if note and str(note).strip():
                    fields.append("note = :note")
                    params["note"] = str(note).strip()
                if item and str(item).strip():
                    fields.append("item = :item")
                    params["item"] = str(item).strip()
                if weight_kg is not None and str(weight_kg).strip() != "":
                    fields.append("weight_kg = :weight")
                    params["weight"] = _qty(weight_kg)
                if not fields:
                    return json.dumps({"error": "нечего менять: передай state, qty, route, note или item"}, ensure_ascii=False)
                fields.append("updated_at = :now")
                await session.execute(
                    text(f"UPDATE chain_node SET {', '.join(fields)} WHERE chat_id = :cid AND id = :id"), params
                )
                await session.commit()
                tree = await self._tree_payload(session, cid)
            tree = tree or {"flat": [], "counts": {}, "text": ""}
            node_view = next((n for n in tree.get("flat") or [] if n["id"] == str(row.get("id"))), {})
            payload = {
                "status": "updated", **self._hint(st_dict),
                "node": node_view,
                "counts": tree.get("counts"),
                "tree_text": tree.get("text"),
            }
            if node_view.get("state") == "make" and not node_view.get("ops"):
                payload["warning"] = "узел помечен «производим», но маршрута операций нет: передай route"
            return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("node_set error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def node_remove(
        self,
        node: str,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Удалить узел вместе со всеми вложенными. Нужно, когда верификатор забраковал разбиение и его надо переделать.

        :param node: id узла или его название.
        :return: JSON с деревом после удаления
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "node_remove")
                if gate_error:
                    return gate_error
                row, err = await self._node_lookup(session, cid, node)
                if err:
                    return json.dumps({"error": err}, ensure_ascii=False)
                assert row is not None
                if not (row.get("parent") or ""):
                    return json.dumps(
                        {
                            "error": "корень не удаляется: изделие остаётся",
                            "hint": "переделывай состав детьми — node_add и node_remove по детям, "
                            "корень заводится один раз через nodes_init",
                        },
                        ensure_ascii=False,
                    )
                subtree = (
                    await session.execute(
                        text(
                            "WITH RECURSIVE sub(id) AS ("
                            " SELECT id FROM chain_node WHERE chat_id = :cid AND id = :id"
                            " UNION ALL"
                            " SELECT n.id FROM chain_node n JOIN sub ON n.parent_id = sub.id WHERE n.chat_id = :cid)"
                            " SELECT id FROM sub"
                        ),
                        {"cid": cid, "id": str(row["id"])},
                    )
                ).all()
                ids = [str(r[0]) for r in subtree]
                for node_id in ids:
                    await session.execute(
                        text("DELETE FROM chain_node WHERE chat_id = :cid AND id = :id"),
                        {"cid": cid, "id": node_id},
                    )
                    await session.execute(
                        text("DELETE FROM chain_offer WHERE chat_id = :cid AND node_id = :id"),
                        {"cid": cid, "id": node_id},
                    )
                    await session.execute(
                        text("DELETE FROM chain_candidate WHERE chat_id = :cid AND node_id = :id"),
                        {"cid": cid, "id": node_id},
                    )
                await session.commit()
                tree = await self._tree_payload(session, cid)
            return json.dumps(
                {
                    "status": "removed",
                    "removed": ids,
                    "counts": tree.get("counts") if tree else {"total": 0},
                    "tree_text": tree.get("text") if tree else "",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("node_remove error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def node_collapse(
        self,
        node: str,
        collapsed: str = "true",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Свернуть или развернуть ветку: свёрнутый узел остаётся в дереве со всем содержимым, но не показывается.

        :param node: id узла или его название.
        :param collapsed: "true" — свернуть, "false" — развернуть.
        :return: JSON с деревом
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            flag = 1 if str(collapsed).strip().lower() in ("1", "true", "да", "yes") else 0
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                row, err = await self._node_lookup(session, cid, node)
                if err:
                    return json.dumps({"error": err}, ensure_ascii=False)
                assert row is not None
                await session.execute(
                    text("UPDATE chain_node SET collapsed = :flag, updated_at = :now WHERE chat_id = :cid AND id = :id"),
                    {"cid": cid, "id": str(row["id"]), "flag": flag, "now": _now()},
                )
                await session.commit()
                tree = await self._tree_payload(session, cid)
            return json.dumps(
                {
                    "status": "collapsed" if flag else "expanded",
                    "node": str(row["id"]),
                    "counts": tree.get("counts") if tree else {},
                    "tree_text": tree.get("text") if tree else "",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("node_collapse error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def nodes_get(
        self,
        view: str = "tree",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Прочитать дерево цепочки: что изделие содержит, что уже куплено, что производим, где пробелы.

        :param view: tree — дерево целиком, flat — плоский список с путями, text — только текстовая схема, counts — сводка.
        :return: JSON с деревом, текстовой схемой и сводкой
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            view = (view or "tree").strip().lower()
            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps(
                        {"chat_id": cid, "exists": False, "hint": "дерево не заведено: сначала nodes_init"},
                        ensure_ascii=False,
                    )
                tree = await self._tree_payload(session, cid)
            if not tree:
                return json.dumps(
                    {"chat_id": cid, "exists": False, "hint": "дерево не заведено: сначала nodes_init"},
                    ensure_ascii=False,
                )
            payload = {"chat_id": cid, "exists": True, "counts": tree["counts"], "text": tree["text"]}
            if view in ("tree", "all"):
                payload["roots"] = tree["roots"]
            if view in ("flat", "all"):
                payload["flat"] = tree["flat"]
            if view == "counts":
                payload.pop("text", None)
            return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("nodes_get error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def offer_save(
        self,
        node: str,
        company: str,
        city: str = "",
        price_rub=None,
        lead_days=None,
        terms: str = "",
        basis: str = "",
        price_unit: str = "unit",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Записать предложение по узлу: кто может предоставить этот объект — продать готовым или изготовить.

        Узел закупки остаётся нормальным концом ветки, пока есть предложение; нет предложения — это пробел (state=gap).

        :param node: id узла или его название.
        :param company: Компания из базы предприятий.
        :param city: Город.
        :param price_rub: Цена, ₽ (за единицу). Пусто — неизвестна.
        :param lead_days: Срок, дней. Пусто — неизвестен.
        :param terms: Условия: «готовое изделие по спецификации» или «изготовление по ТЗ».
        :param price_unit: "unit" — цена за штуку, "kg" — цена за килограмм (тогда нужна масса узла: weight_kg).
        :param basis: На основании чего отнесено к узлу — цитата из карточки компании.
        :return: JSON с предложением и числом предложений по узлу
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            company = (company or "").strip()
            if not company:
                return json.dumps({"error": "нужно название компании"}, ensure_ascii=False)
            unit_kind = (price_unit or "unit").strip().lower()
            if unit_kind not in ("unit", "kg"):
                return json.dumps({"error": "price_unit — только \"unit\" или \"kg\""}, ensure_ascii=False)
            price_value = None if str(price_rub).strip() in ("", "None") else _qty(price_rub)
            if price_value is not None and price_value <= 0:
                return json.dumps({"error": "цена должна быть больше нуля"}, ensure_ascii=False)
            norm_company = " ".join(company.lower().replace("ё", "е").split())
            generic_only = {
                "торговый дом", "тд", "продавец", "поставщик", "фабрика", "завод", "склад",
                "магазин", "база", "цех", "артель", "комбинат", "мастерская", "производство",
            }
            if norm_company in generic_only:
                return json.dumps(
                    {
                        "error": "это категория, а не компания",
                        "hint": "напиши название из базы дословно, например «ТД «Кедр»» или «ООО «Пласт-Форма»»; "
                        "«Торговый дом» без имени проверить нельзя",
                    },
                    ensure_ascii=False,
                )
            if re.search(r"[A-Za-z]", company):
                return json.dumps(
                    {
                        "error": "в названии компании латиница",
                        "hint": "пиши как в базе, русскими буквами: «ООО «Пласт-Форма»»",
                    },
                    ensure_ascii=False,
                )
            looks_like_company = any(
                token in company.lower()
                for token in ("ооо", "ао ", "пао", "зао", "ип ", "завод", "цех", "артель", "база", "комбинат", "фабрика", "мастерская", "торговый дом", "тд ")
            ) or company.strip().startswith(("ИП", "ООО", "АО", "ЗАО", "ПАО"))
            if not looks_like_company:
                return json.dumps(
                    {
                        "error": "название компании не похоже на компанию из базы",
                        "hint": "пиши дословно из базы: «ООО «Крепёж-Опт»», «ИП Кузьминых, цех «Токарка-43»». "
                        "«Торговый дом», «Продавец», «Фабрика мебели» — это категория, а не компания",
                    },
                    ensure_ascii=False,
                )
            if len((basis or "").strip()) < 10:
                return json.dumps(
                    {
                        "error": "нужно основание: цитата из карточки компании",
                        "hint": "без цитаты предложение не проверить, а непроверенное предложение — это деньги клиента",
                    },
                    ensure_ascii=False,
                )
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                st_dict, gate_error = await self._enter(session, cid, "offer_save")
                if gate_error:
                    return gate_error
                row, err = await self._node_lookup(session, cid, node)
                if err:
                    return json.dumps({"error": err}, ensure_ascii=False)
                assert row is not None
                # на раскрытии предложение имеет смысл только для покупной заготовки
                if (st_dict or {}).get("step") in ("expand_build", "expand_verify") and str(
                    row.get("state") or ""
                ) != "buy":
                    return json.dumps(
                        {
                            "error": "на раскрытии предложение пишется только для покупного узла",
                            "node_state": row.get("state"),
                            "hint": "если узел покупается — сначала node_set(node, state=\"buy\"), потом offer_save; "
                            "предложения по остальным узлам оформляются на шаге offers",
                            **self._hint(st_dict),
                        },
                        ensure_ascii=False,
                    )
                await session.execute(
                    text(
                        "INSERT INTO chain_offer (chat_id, node_id, company, city, price_rub, price_unit, lead_days, terms, basis, updated_at) "
                        "VALUES (:cid, :nid, :company, :city, :price, :punit, :days, :terms, :basis, :now) "
                        "ON CONFLICT(chat_id, node_id, company) DO UPDATE SET city = :city, price_rub = :price, "
                        "price_unit = :punit, lead_days = :days, terms = :terms, basis = :basis, updated_at = :now"
                    ),
                    {
                        "cid": cid,
                        "nid": str(row["id"]),
                        "company": company,
                        "city": (city or "").strip(),
                        "price": price_value,
                        "punit": unit_kind,
                        "days": None if str(lead_days).strip() in ("", "None") else _qty(lead_days),
                        "terms": (terms or "").strip(),
                        "basis": (basis or "").strip(),
                        "now": _now(),
                    },
                )
                await session.commit()
                count = (
                    await session.execute(
                        text("SELECT COUNT(*) FROM chain_offer WHERE chat_id = :cid AND node_id = :nid"),
                        {"cid": cid, "nid": str(row["id"])},
                    )
                ).scalar()
                # предложение есть — значит узел больше не пробел: он куплен (или остаётся производимым)
                new_state = str(row.get("state") or "open")
                if new_state in ("gap", "open"):
                    new_state = "buy"
                    await session.execute(
                        text("UPDATE chain_node SET state = 'buy', updated_at = :now WHERE chat_id = :cid AND id = :id"),
                        {"cid": cid, "id": str(row.get("id")), "now": _now()},
                    )
                    await session.commit()
            return json.dumps(
                {
                    "status": "saved",
                    "node": str(row["id"]),
                    "item": row["item"],
                    "company": company,
                    "offers_for_node": int(count or 0),
                    "state": new_state,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("offer_save error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    # --- циклы: цепочка, разбиение, раскрытие ---------------------------------

    async def _load_state(self, session, cid):
        row = (
            await session.execute(
                text("SELECT state, version FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
            )
        ).first()
        if not row:
            return None, None
        state = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        return state, row[1]

    async def _save_state(self, session, cid, state) -> int:
        problems = _validate(state)
        if problems:
            raise ValueError("состояние не прошло проверку: " + "; ".join(problems))
        payload = {"cid": cid, "state": json.dumps(state, ensure_ascii=False), "now": _now()}
        # SQLite отвечает "database is locked", когда модель шлёт записи пачкой.
        # Своя очередь снимает большую часть случаев, повтор — остаток.
        last = None
        for attempt in range(5):
            try:
                await session.execute(
                    text(
                        "UPDATE chain_state SET state = :state, version = version + 1, updated_at = :now "
                        "WHERE chat_id = :cid"
                    ),
                    payload,
                )
                await session.commit()
                last = None
                break
            except Exception as e:
                last = e
                if "locked" not in str(e).lower():
                    raise
                await session.rollback()
                await asyncio.sleep(0.15 * (attempt + 1))
        if last is not None:
            raise last
        return (
            await session.execute(text("SELECT version FROM chain_state WHERE chat_id = :cid"), {"cid": cid})
        ).scalar()

    async def cycle_start(
        self,
        kind: str = "chain",
        node: str = "",
        goal: str = "",
        budget: int = 0,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Открыть цикл работы: вся цепочка, разбиение узла или раскрытие узла. Вызывать в начале цикла.

        Повторный вызов после брака верификатора — это следующая попытка того же цикла: замечания предыдущей попытки возвращаются в ответе.

        :param kind: chain (вся цепочка), split (разбиение узла на сборочные единицы), expand (раскрытие узла в производство).
        :param node: Узел цикла для split и expand — id или название.
        :param goal: Цель цикла одним предложением.
        :param budget: Лимит попыток. 0 — по умолчанию: цепочка 6, разбиение 3, раскрытие 3.
        :return: JSON с состоянием цикла; при stop=true цикл исчерпан и нужен вопрос пользователю
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            kind = (kind or "chain").strip().lower()
            if kind not in CYCLE_KINDS:
                return json.dumps({"error": "'kind' — одно из: " + ", ".join(CYCLE_KINDS)}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "cycle_start")
                if gate_error:
                    return gate_error
                state, _ = await self._load_state(session, cid)
                if state is None:
                    return json.dumps({"error": "состояние не заведено: сначала state_init"}, ensure_ascii=False)
                node_ref = (node or "").strip()
                if node_ref:
                    row, err = await self._node_lookup(session, cid, node_ref)
                    if err:
                        return json.dumps({"error": err}, ensure_ascii=False)
                    assert row is not None
                    node_ref = str(row["id"])
                cycles = cycles_of(state)
                key = cycle_key(kind, node_ref)
                current = cycles.get(key) or {}
                same = bool(current)
                # Раскрытие идёт параллельно по узлам: у каждого свой цикл. Структурный
                # цикл (разбиение, цепочка) по-прежнему один — их два одновременно не бывает.
                if kind in ("split", "chain"):
                    for other_key, other in cycles.items():
                        if other_key == key or other.get("kind") != kind:
                            continue
                        if other.get("status") == "open":
                            return json.dumps(
                                {
                                    "error": "цикл «%s» уже открыт" % kind,
                                    "hint": "закрой его через cycle_accept (с отчётом верификатора) или cycle_reject, "
                                    "потом открывай следующий. Иначе узел останется непроверенным",
                                    "open_cycle": other,
                                },
                                ensure_ascii=False,
                            )
                status = current.get("status") or "idle"
                if same and status == "open":
                    attempt = int(current.get("attempt") or 1)
                    note = "цикл уже открыт"
                elif same and status in ("rejected", "stopped"):
                    attempt = int(current.get("attempt") or 0) + 1
                    note = "следующая попытка после брака"
                else:
                    attempt = 1
                    note = "цикл открыт"
                total_budget = (
                    int(budget)
                    if budget
                    else int(current.get("budget") or 0) if same and current.get("budget") else CYCLE_BUDGETS[kind]
                )
                gaps = current.get("gaps") if same else []
                exhausted = attempt > total_budget
                if exhausted:
                    attempt = total_budget
                new_status = "stopped" if exhausted else "open"
                cycle = {
                    "kind": kind,
                    "node": node_ref,
                    "started_at": _now(),
                    "attempt": attempt,
                    "budget": total_budget,
                    "status": new_status,
                    "goal": (goal or current.get("goal") or "").strip() if same else (goal or "").strip(),
                    "gaps": gaps if isinstance(gaps, list) else [],
                    "note": note,
                }
                cycles[key] = cycle
                state["cycles"] = cycles
                # «cycle» — зеркало последнего тронутого цикла: на него смотрят подсказки
                state["cycle"] = cycle
                if kind == "chain":
                    state["round"] = {
                        "number": attempt,
                        "budget": total_budget,
                        "goal": cycle["goal"],
                        "status": "open" if new_status == "open" else "stopped",
                    }
                version = await self._save_state(session, cid, state)
            return json.dumps(
                {
                    "status": new_status,
                    "chat_id": cid,
                    "version": version,
                    "cycle": state["cycle"],
                    "open_cycles": open_cycles(state),
                    "attempts_left": max(0, total_budget - attempt),
                    "stop": new_status == "stopped",
                    "hint": (
                        "бюджет попыток исчерпан: останови цикл и задай пользователю вопрос, что делать дальше"
                        if new_status == "stopped"
                        else "исправь замечания из gaps и запиши результат в дерево"
                    ),
                    "summary": _summary(state),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("cycle_start error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def cycle_reject(
        self,
        gaps: str,
        note: str = "",
        node: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Записать брак цикла: замечания верификатора структурой, чтобы следующая попытка их видела и не повторяла ту же ошибку.

        :param gaps: JSON-массив замечаний: [{"code":"no_fasteners","text":"не учтён крепёж","node":"n3"}] или просто строки.
        :param note: Общий вердикт верификатора одной строкой.
        :param node: id узла, если открыто несколько циклов раскрытия (иначе — последний открытый).
        :return: JSON со состоянием цикла и остатком попыток
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            clean = _norm_gaps(gaps)
            if not clean and (note or "").strip():
                # модель часто присылает только текстовый вердикт — принимаем его как одно замечание
                clean = [{"code": "verifier_note", "text": note.strip()}]
            if not clean:
                return json.dumps(
                    {
                        "error": "нужен хотя бы один пробел в gaps",
                        "hint": "передай gaps='[{\"code\":\"no_route\",\"text\":\"нет маршрута\"}]' "
                        "или заполни note одной строкой — он будет записан как замечание",
                    },
                    ensure_ascii=False,
                )
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "cycle_reject")
                if gate_error:
                    return gate_error
                state, _ = await self._load_state(session, cid)
                if state is None:
                    return json.dumps({"error": "состояние не заведено"}, ensure_ascii=False)
                cycle = _cycle_target(state, node)
                if not cycle.get("kind"):
                    return json.dumps(
                        {
                            "error": "цикл не открыт: сначала cycle_start",
                            "hint": "укажи node=, если открыто несколько циклов раскрытия",
                            "open_cycles": open_cycles(state),
                        },
                        ensure_ascii=False,
                    )
                cycle["status"] = "rejected"
                cycle["gaps"] = clean
                if note:
                    cycle["note"] = note.strip()
                cycles_of(state)[cycle_key(cycle.get("kind"), cycle.get("node"))] = cycle
                state["cycle"] = cycle
                if cycle["kind"] == "chain" and isinstance(state.get("round"), dict):
                    state["round"]["status"] = "rejected"
                version = await self._save_state(session, cid, state)
            return json.dumps(
                {
                    "status": "rejected",
                    "chat_id": cid,
                    "version": version,
                    "cycle": cycle,
                    "attempts_left": max(0, int(cycle.get("budget") or 0) - int(cycle.get("attempt") or 0)),
                    "hint": "следующий cycle_start по тому же узлу даст новую попытку с этими замечаниями",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("cycle_reject error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def cycle_accept(
        self,
        note: str = "",
        verdict: str = "",
        node: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Закрыть цикл как принятый. Замечания предыдущих попыток снимаются, в решения пишется запись.

        :param note: Чем принято: цитата из отчёта верификатора.
        :param verdict: Вердикт верификатора: «ЗАКРЫТО» или «ПРИНЯТО». Без вердикта принять цикл нельзя.
        :param node: id узла, если открыто несколько циклов раскрытия (иначе — последний открытый).
        :return: JSON с состоянием цикла либо отказ, если верификатора не было
        """
        from open_webui.internal.db import get_async_db

        try:
            if not self.valves.ENABLE_WRITE:
                return json.dumps({"error": "запись отключена настройкой инструмента"}, ensure_ascii=False)
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                ready_error = await self._write_ready(session)
                if ready_error:
                    return json.dumps({"error": ready_error}, ensure_ascii=False)
                st_dict, gate_error = await self._enter(session, cid, "cycle_accept")
                if gate_error:
                    return gate_error
                state, _ = await self._load_state(session, cid)
                if state is None:
                    return json.dumps({"error": "состояние не заведено"}, ensure_ascii=False)
                cycle = _cycle_target(state, node)
                if not cycle.get("kind"):
                    # цикл не открывали (шаг закрылся на вердикте): засчитываем приёмку
                    # как первую попытку, иначе вердикт верификатора пропадает впустую
                    cycle = {
                        "kind": "expand" if (st_dict or {}).get("step") == "expand_verify" else "split",
                        "node": "",
                        # вердикт мог быть записан раньше «старта»: свежесть проверять не по чему
                        "started_at": 0,
                        "attempt": 1,
                        "budget": CYCLE_BUDGETS.get("expand", 3),
                        "status": "open",
                        "goal": "",
                        "gaps": [],
                        "note": "цикл не открывался: засчитан по вердикту",
                    }
                    state["cycle"] = cycle
                started_at = int(cycle.get("started_at") or 0)
                verdict_ok = False
                verdict_source = ""
                rows = (
                    await session.execute(
                        text("SELECT name, content, updated_at FROM chain_part WHERE chat_id = :cid"), {"cid": cid}
                    )
                ).all()
                # Вердиктов может быть несколько (по узлам). Для цикла expand берём отчёт
                # своего узла: чужой вердикт не должен закрывать этот узел.
                own_ref = ""
                if cycle.get("kind") == "expand" and cycle.get("node"):
                    own_ref = str(cycle.get("node"))
                    try:
                        item_row = (
                            await session.execute(
                                text("SELECT item FROM chain_node WHERE chat_id = :cid AND id = :nid"),
                                {"cid": cid, "nid": own_ref},
                            )
                        ).first()
                        own_item = str((item_row[0] if item_row else "") or "").lower()
                    except Exception:
                        own_item = ""
                else:
                    own_item = ""
                others = []
                if own_ref:
                    for n in await self._node_rows(session, cid):
                        if str(n.get("id")) == own_ref:
                            continue
                        name_other = str(n.get("item") or "").lower()
                        if name_other:
                            others.append(name_other)

                kind_words = {
                    "expand": ("expand", "раскрыв"),
                    "split": ("split", "разбив"),
                    "chain": ("chain", "цепоч"),
                }
                own_words = kind_words.get(str(cycle.get("kind") or ""), ())
                foreign_words = [
                    w for k, ws in kind_words.items() if k != cycle.get("kind") for w in ws
                ]

                fresh_parts = []
                for pos_name, pos_text, pos_at in rows:
                    low_name = str(pos_name or "").lower()
                    low_text = str(pos_text or "").upper()
                    if not ("вердикт" in low_name or "верификатор" in low_name):
                        continue
                    if "ЗАКРЫТО" not in low_text and "ПРИНЯТО" not in low_text:
                        continue
                    if int(pos_at or 0) < started_at:
                        continue
                    # отчёт другого вида цикла (вердикт-split) этот цикл не закрывает
                    if own_words and any(word in low_name for word in foreign_words):
                        continue
                    fresh_parts.append((str(pos_name), low_name, int(pos_at or 0)))

                for name, low_name, _at in fresh_parts:
                    if own_ref and (own_ref in low_name or (own_item and own_item in low_name)):
                        verdict_ok, verdict_source = True, name
                        break
                if not verdict_ok:
                    for name, low_name, _at in fresh_parts:
                        if own_ref and any(other in low_name for other in others if other != own_item):
                            continue  # вердикт другого узла
                        verdict_ok, verdict_source = True, name
                        break
                if verdict_ok and cycle.get("kind") == "expand":
                    # раскрытие без оснований и цен не принимается: пустой маршрут — это не производство
                    node_ref = str(cycle.get("node") or "")
                    route = []
                    try:
                        row = (
                            await session.execute(
                                text("SELECT route FROM chain_node WHERE chat_id = :cid AND id = :nid"),
                                {"cid": cid, "nid": node_ref},
                            )
                        ).first()
                        route = json.loads((row[0] if row else "[]") or "[]")
                    except Exception:
                        route = []
                    real = [
                        op
                        for op in route
                        if not str((op or {}).get("basis") or "").strip().lower().startswith("пробел")
                    ]
                    node_state = ""
                    try:
                        st_row = (
                            await session.execute(
                                text("SELECT state, note FROM chain_node WHERE chat_id = :cid AND id = :nid"),
                                {"cid": cid, "nid": node_ref},
                            )
                        ).first()
                        node_state = str((st_row[0] if st_row else "") or "")
                        node_note = str((st_row[1] if st_row else "") or "").strip()
                    except Exception:
                        node_note = ""
                    if (not route or not real) and node_state == "gap" and node_note:
                        # узел закрыт пробелом с причиной: вердикт «пробел обоснован» принимается
                        route, real = [], []
                    elif not route or not real:
                        return json.dumps(
                            {
                                "error": "раскрытие не принимается: у всех операций основание — пробел",
                                "hint": "спроси пользователя через chain_ask: принять маршрут как допущение или оставить "
                                "узел пробелом. Если пользователь подтвердил — перепиши basis операций как "
                                "«пользователь: допущение подтверждено» и повтори cycle_accept. Основания ищутся "
                                "у аналитика (ГОСТ, ТУ, квалитет, оборудование); маршрут из одних «пробелов» — "
                                "это не цепочка, а видимость работы",
                                "node": node_ref,
                                "operations": len(route),
                                "with_basis": len(real),
                                "call": {
                                    "tool": "chain_ask",
                                    "arguments": {
                                        "questions": [
                                            {
                                                "id": "route_basis",
                                                "header": "Маршрут без ГОСТ",
                                                "question": "У операций маршрута нет ГОСТ-основания. Как поступить?",
                                                "options": [
                                                    {
                                                        "label": "Принять как допущение",
                                                        "description": "Маршрут остаётся, basis помечается «пользователь: "
                                                        "допущение подтверждено», в итоге это оценка",
                                                    },
                                                    {
                                                        "label": "Оставить узлом-пробелом",
                                                        "description": "Узел не раскрывается, попадает в перечень пробелов",
                                                    },
                                                ],
                                            }
                                        ]
                                    },
                                },
                            },
                            ensure_ascii=False,
                        )
                if not verdict_ok:
                    return json.dumps(
                        {
                            "error": "цикл нельзя закрыть без свежего отчёта верификатора",
                            "hint": "породи суб-агента-верификатора по этому циклу и сохрани его отчёт через part_save "
                            "под именем «вердикт-<вид цикла>». Отчёт должен быть записан после cycle_start, "
                            "свой вердикт вместо отчёта не принимается: любая ошибка — деньги клиента",
                            "cycle_started_at": started_at,
                        },
                        ensure_ascii=False,
                    )
                note = note or f"вердикт из песочницы: {verdict_source}"
                if cycle.get("node"):
                    await session.execute(
                        text("UPDATE chain_node SET verified = 1, updated_at = :now WHERE chat_id = :cid AND id = :id"),
                        {"cid": cid, "id": str(cycle["node"]), "now": _now()},
                    )
                cycle["status"] = "accepted"
                cycle["gaps"] = []
                cycles_of(state)[cycle_key(cycle.get("kind"), cycle.get("node"))] = cycle
                state["cycle"] = cycle
                decision_text = f"цикл {cycle['kind']} принят"
                if cycle.get("node"):
                    decision_text += f" по узлу {cycle['node']}"
                if note:
                    decision_text += f": {note.strip()}"
                decisions = state.get("decisions") or []
                decisions.append({"round": cycle.get("attempt"), "text": decision_text})
                state["decisions"] = decisions
                state["cycle"] = cycle
                if cycle["kind"] == "chain" and isinstance(state.get("round"), dict):
                    state["round"]["status"] = "closed"
                version = await self._save_state(session, cid, state)
            return json.dumps(
                {
                    "status": "accepted", **self._hint(st_dict),
                    "chat_id": cid,
                    "version": version,
                    "cycle": cycle,
                    "summary": _summary(state),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("cycle_accept error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def split_check(
        self,
        node: str,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Формальная проверка разбиения узла: то, что можно проверить без рассуждений. Содержательную полноту оценивает верификатор разбиения.

        :param node: id узла или его название — тот узел, который разбивали.
        :return: JSON с вердиктом: ok, перечень нарушений и состав детей
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps(
                        {"chat_id": cid, "exists": False, "ok": False, "violations": [{"code": "no_tree", "text": "дерево не заведено"}]},
                        ensure_ascii=False,
                    )
                row, err = await self._node_lookup(session, cid, node)
                if err:
                    return json.dumps({"error": err}, ensure_ascii=False)
                assert row is not None
                data = await self._node_rows(session, cid)
                tree = await self._tree_payload(session, cid)
            parent_id = str(row["id"])
            children = [c for c in data if str(c.get("parent_id") or "") == parent_id]
            violations = []
            flat = {n["id"]: n for n in (tree.get("flat") or [])} if tree else {}
            parent_path = flat.get(parent_id, {}).get("path", str(row["item"]))
            if len(children) == 0:
                violations.append(
                    {"code": "no_children", "text": f"у узла «{parent_path}» нет детей — разбиение не сделано", "node": parent_id}
                )
            if len(children) == 1:
                violations.append(
                    {"code": "single_child", "text": f"у узла «{parent_path}» один ребёнок — это не разбиение", "node": parent_id}
                )
            generic = ("прочее", "разное", "остальное", "прочие", "комплектующие", "материалы")
            seen_names = {}
            for child in children:
                cid_child = str(child["id"])
                item = str(child["item"] or "").strip()
                path = flat.get(cid_child, {}).get("path", item)
                try:
                    qty_value = float(str(child.get("qty")).replace(",", "."))
                except Exception:
                    qty_value = 0.0
                if qty_value <= 0:
                    violations.append(
                        {"code": "no_qty", "text": f"у «{path}» не указано количество", "node": cid_child}
                    )
                if item.lower() in generic and not str(child.get("note") or "").strip():
                    violations.append(
                        {
                            "code": "generic_item",
                            "text": f"позиция «{item}» без расшифровки: перечисли, что именно входит",
                            "node": cid_child,
                        }
                    )
                key = item.lower()
                if key and key in seen_names:
                    violations.append(
                        {
                            "code": "duplicate_name",
                            "text": f"«{item}» встречается у родителя дважды — объедини в количество или переименуй",
                            "node": cid_child,
                        }
                    )
                seen_names[key] = cid_child
            return json.dumps(
                {
                    "chat_id": cid,
                    "node": parent_id,
                    "path": parent_path,
                    "ok": not violations,
                    "violations": violations,
                    "children": [
                        {"id": c["id"], "item": c["item"], "qty": c["qty"], "state": c["state"]} for c in children
                    ],
                    "hint": (
                        "разбиение прошло формальную проверку; содержательную полноту оценивает верификатор"
                        if not violations
                        else "исправь нарушения и проверь снова"
                    ),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("split_check error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def chain_calc(
        self,
        save: str = "true",
        constraints: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Пересчитать цепочку по дереву: стоимость снизу вверх, срок критическим путём, километры по городам, сравнение «купить / произвести» в каждом узле.

        Вызывать после любого раскрытия или правки узла. Модель для пересчёта не нужна — это арифметика.

        :param save: "true" — записать итог в состояние (optimization.result), чтобы он не терялся.
        :param constraints: JSON: {"budget_rub": 0, "deadline_days": 0}. Нарушения возвращаются списком.
        :return: JSON с итогами по изделию, узлами, пробелами и незавершёнными расчётами
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps({"chat_id": cid, "exists": False, "error": "дерево не заведено"}, ensure_ascii=False)
                state, _ = await self._load_state(session, cid)
                if state is None:
                    return json.dumps({"error": "состояние не заведено: сначала state_init"}, ensure_ascii=False)
                _, gate_error = await self._enter(session, cid, "chain_calc")
                if gate_error:
                    return gate_error
                tree = await self._tree_payload(session, cid)
                if not tree:
                    return json.dumps({"chat_id": cid, "exists": False, "error": "дерево не заведено: сначала nodes_init"}, ensure_ascii=False)

                optimization = state.get("optimization") or {}
                criterion = str(optimization.get("param") or "price").strip().lower()
                if criterion not in ("price", "time"):
                    criterion = "price"
                cons = _json(constraints, {}) or {}
                if not isinstance(cons, dict):
                    cons = {}

                # кандидаты по операциям: из них берётся цена производства, если её нет в маршруте
                candidates: dict = {}
                try:
                    rows = (
                        await session.execute(
                            text(
                                "SELECT node_id, operation, candidates FROM chain_candidate "
                                "WHERE chat_id = :cid"
                            ),
                            {"cid": cid},
                        )
                    ).all()
                    for node_ref, op_name, blob in rows:
                        try:
                            items = blob if isinstance(blob, list) else json.loads(blob or "[]")
                        except Exception:
                            items = []
                        candidates.setdefault(str(node_ref or ""), {})[str(op_name or "").strip()] = items
                except Exception:
                    candidates = {}

                records, totals, critical, transitions = _calc_tree(
                    tree["roots"], criterion, candidates
                )

                nodes_out = [records[nid] for nid in records]
                gaps, incomplete, comparisons = [], [], []
                for rec in nodes_out:
                    if rec["state"] == "gap":
                        gaps.append({"id": rec["id"], "path": rec["path"], "text": "некуда купить: предложений нет"})
                    if rec["state"] == "buy" and rec["unit_cost"] is None:
                        gaps.append(
                            {"id": rec["id"], "path": rec["path"], "text": "помечено «куплено», но предложения с ценой нет"}
                        )
                    if rec["state"] == "make":
                        reasons = []
                        if not rec["ops"]:
                            reasons.append("нет маршрута операций")
                        for child_id in rec.get("children") or []:
                            child = records.get(child_id) or {}
                            if child.get("unit_cost") is not None:
                                continue
                            if child.get("offer") and (child.get("offer") or {}).get("price_unit") == "kg":
                                reasons.append(
                                    "вход «%s» [%s]: цена за кг без массы — задай weight_kg"
                                    % (child.get("item"), child_id)
                                )
                            else:
                                reasons.append(
                                    "вход «%s» [%s] без решения и цены" % (child.get("item"), child_id)
                                )
                        if rec["unit_make"] is None and rec["ops"]:
                            reasons.append(
                                "в маршруте или во входах не хватает цен: передай кандидатам rate_rub_hour и hours_est "
                                "(цена операции = ставка × время) или cost_rub"
                            )
                        if rec["days"] is None and rec["ops"]:
                            reasons.append("не хватает сроков по операциям или ветвям")
                        if reasons:
                            incomplete.append({"id": rec["id"], "path": rec["path"], "reasons": reasons})
                    if rec["compare"]:
                        comparisons.append({"id": rec["id"], "path": rec["path"], **rec["compare"]})

                cheaper = [c for c in comparisons if c["cheaper"] == "buy"]
                unverified = [
                    {"id": rec["id"], "path": rec["path"]}
                    for rec in nodes_out
                    if rec["state"] == "make" and not rec.get("verified")
                ]

                # ограничения пользователя
                violations = []
                budget = _num_or_none(cons.get("budget_rub"))
                deadline = _num_or_none(cons.get("deadline_days"))
                if budget is not None and totals["cost_rub"] is not None and totals["cost_rub"] > budget:
                    violations.append(
                        {"code": "budget", "text": f"стоимость {totals['cost_rub']} ₽ больше бюджета {budget:g} ₽"}
                    )
                if deadline is not None and totals["days"] is not None and totals["days"] > deadline:
                    violations.append(
                        {"code": "deadline", "text": f"срок {totals['days']} дн. больше предельного {deadline:g} дн."}
                    )
                seen_violations = set()
                unique_violations = []
                for v in violations:
                    if v["text"] not in seen_violations:
                        seen_violations.add(v["text"])
                        unique_violations.append(v)
                violations = unique_violations

                payload = {
                    "chat_id": cid,
                    "criterion": criterion,
                    "totals": totals,
                    "roots": [records[r["id"]] for r in tree["roots"]],
                    "nodes": nodes_out,
                    "counts": tree["counts"],
                    "gaps": gaps,
                    "incomplete": incomplete,
                    "compare": comparisons,
                    "cheaper_to_buy": [c["path"] for c in cheaper],
                    "critical_path": [records[i]["path"] for i in critical if i in records],
                    "logistics_km": totals.get("logistics_km"),
                    "logistics_rub": totals.get("logistics_rub"),
                    "transitions": transitions,
                    "constraints": cons,
                    "violations": violations,
                    "feasible": not violations,
                    "unverified": unverified,
                    "note": (
                        "стоимость не посчитана: у части ветвей нет цен"
                        if totals["cost_rub"] is None
                        else None
                    )
                    or ("срок не посчитан: у части ветвей нет сроков" if totals["days"] is None else None),
                }

                if str(save).strip().lower() in ("1", "true", "да", "yes"):
                    state["optimization"] = {
                        **(state.get("optimization") or {}),
                        "result": {
                            "cost_rub": totals["cost_rub"],
                            "days": totals["days"],
                            "logistics_km": totals.get("logistics_km"),
                            "logistics_rub": totals.get("logistics_rub"),
                            "criterion": criterion,
                            "feasible": not violations,
                            "violations": len(violations),
                            "unverified": [u["path"] for u in unverified],
                            "nodes": len(nodes_out),
                            "gaps": len(gaps),
                            "incomplete": len(incomplete),
                            "cheaper_to_buy": len(cheaper),
                            "comparisons": [
                                {
                                    "id": c["id"],
                                    "path": c["path"],
                                    "buy_rub": c["buy_rub"],
                                    "make_rub": c["make_rub"],
                                    "cheaper": c["cheaper"],
                                }
                                for c in comparisons[:40]
                            ],
                            "critical_path": [records[i]["path"] for i in critical if i in records],
                            # экономика по узлам: схеме нужно и «купить», и «произвести»,
                            # чтобы переключатель считал оба варианта без модели
                            "by_node": {
                                rid: {
                                    "item": rec["item"],
                                    "qty": rec["qty"],
                                    "state": rec["state"],
                                    "unit_buy": rec["unit_buy"],
                                    "unit_make": rec["unit_make"],
                                    "unit_cost": rec["unit_cost"],
                                    "days": rec["days"],
                                    "alternatives": rec.get("alternatives") or {},
                                    "children": list(rec["children"]),
                                    "has_route": bool(rec["ops"]),
                                    # своя часть производства — операции маршрута:
                                    # переключатель в схеме пересчитывает сборку сам
                                    "ops_cost": (
                                        _round2(sum(float(o["cost_rub"]) for o in rec["ops"]))
                                        if rec["ops"] and all(o.get("cost_rub") is not None for o in rec["ops"])
                                        else None
                                    ),
                                    "ops_days": (
                                        sum(float(o["time_days"]) for o in rec["ops"])
                                        if rec["ops"] and all(o.get("time_days") is not None for o in rec["ops"])
                                        else None
                                    ),
                                    "lead_days": ((rec.get("offer") or {}).get("lead_days")),
                                }
                                for rid, rec in records.items()
                            },
                            "computed_at": _now(),
                        },
                    }
                    payload["version"] = await self._save_state(session, cid, state)
            return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("chain_calc error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    async def chain_next(
        self,
        chat_id: str = "",
        __chat_id__: str = None,
    ) -> str:
        """
        Текущий шаг цепочки и что на нём разрешено. Вызывать перед завершением ответа и после каждого действия.

        Шаг не выбирается моделью: он следует из состояния. Инструмент лишь показывает, где мы и чем шаг закрывается.

        :return: JSON с шагом, списком разрешённых инструментов и признаком завершения
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            async with get_async_db() as session:
                if not await self._tables_present(session):
                    return json.dumps(
                        {
                            "done": False,
                            "step": "init",
                            "next": [{"action": "state_init", "why": "состояние не заведено"}],
                        },
                        ensure_ascii=False,
                    )
                state, _ = await self._load_state(session, cid)
                if state is None:
                    return json.dumps(
                        {
                            "done": False,
                            "step": "init",
                            "next": [{"action": "state_init", "why": "состояние не заведено"}],
                        },
                        ensure_ascii=False,
                    )
                await self._enter(session, cid, "chain_next")
                state, _ = await self._load_state(session, cid)
                snap = await self._snapshot(session, cid, state)
                snap["step"] = (state or {}).get("step") or "init"
                for _ in range(20):
                    if not tick(snap):
                        break
                action = next_action(snap)
                step_name = action.get("step")
                body = STEPS.get(step_name, {})
                instruction = self._instruction(step_name, snap, state)

                if action.get("done"):
                    payload = {
                        "done": True,
                        "step": step_name,
                        "next": [],
                        "hint": "цепочка закрыта: только короткая сводка, инструменты не вызываются",
                        "summary": _summary(state),
                        "result": ((state.get("optimization") or {}).get("result") or {}),
                        "tree": [
                            {"id": n.get("id"), "item": n.get("item"), "state": n.get("state")}
                            for n in (snap.get("nodes") or [])
                        ],
                        "forbid": [
                            {"tool": "state_get", "why": "цепочка закрыта, состояние уже в ответе"},
                            {"tool": "nodes_get", "why": "цепочка закрыта, дерево уже в ответе"},
                            {"tool": "chain_ask", "why": "цепочка закрыта, вопросов больше нет"},
                            {"tool": "generate_chain_diagram", "why": "схема уже построена на шаге diagram"},
                        ],
                    }
                elif action.get("pause"):
                    payload = {
                        "done": False,
                        "step": step_name,
                        "do": instruction.get("say"),
                        "call": instruction.get("call"),
                        "steps": (instruction.get("steps") or [])[:2],
                        "forbid": instruction.get("forbid") or [],
                        "missing": instruction.get("missing"),
                        "next": [
                            {
                                "action": "chain_ask",
                                "why": body.get("title") or "нужен ответ пользователя",
                            }
                        ],
                        "hint": "вызови chain_ask с этим вызовом; он должен быть единственным в ходе"
                    }
                else:
                    instr_forbid = {
                        str(f.get("tool")) for f in (instruction.get("forbid") or []) if isinstance(f, dict) and f.get("tool")
                    }
                    allow_visible = [t for t in (body.get("allow") or []) if t not in instr_forbid]
                    payload = {
                        "done": False,
                        "step": step_name,
                        "title": body.get("title") or "",
                        "allow": allow_visible,
                        "do": instruction.get("say"),
                        "call": instruction.get("call"),
                        "steps": (instruction.get("steps") or [])[:2],
                        "forbid": instruction.get("forbid") or [],
                        "missing": instruction.get("missing"),
                        "next": [
                            {
                                "action": step_name,
                                "why": body.get("title") or "",
                                "allow": allow_visible,
                            }
                        ],
                        "hint": "делай ровно это; шаг переключится сам",
                        "summary": _summary(state),
                    }
                return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("chain_next error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)


    async def chain_ask(
        self,
        questions: list,
        allow_other: bool = True,
        timeout_ms: int = 120000,
        chat_id: str = "",
        __chat_id__: str = None,
        __event_call__: callable = None,
    ) -> str:
        """
        Задать пользователю вопрос и сразу учесть ответ: шаг сдвигается в этом же вызове.

        Обёртка над платформенным ask_user: ответ приходит напрямую в инструмент, а не
        читается потом из чата, поэтому его нельзя перепутать с ответом на другую карточку.
        Разрешён только на шагах-паузах. Если живого клиента нет (голый API), вернёт отказ —
        тогда спрашивай обычным ask_user.

        :param questions: 1-3 вопроса: id, header, question и 2-3 варианта (label, description).
        :param allow_other: разрешить свободный ответ вместо выбора варианта.
        :param timeout_ms: сколько держать карточку открытой, 60 000–240 000.
        :return: JSON: ответ пользователя, новый шаг и подсказка, что делать дальше
        """
        from open_webui.internal.db import get_async_db

        try:
            cid = await self._resolve_chat(chat_id, __chat_id__)
            # модель иногда присылает массив строкой — разворачиваем, иначе карточка не создастся
            if isinstance(questions, str):
                try:
                    questions = json.loads(questions)
                except Exception:
                    return json.dumps(
                        {
                            "error": "questions должен быть массивом объектов",
                            "hint": "передай список вопросов, а не строку: [{id, header, question, options}]",
                        },
                        ensure_ascii=False,
                    )
            if isinstance(questions, dict):
                questions = [questions]
            questions = _split_questions(questions)
            async with get_async_db() as session:
                state, gate_error = await self._enter(session, cid, "chain_ask")
                if gate_error:
                    return json.dumps(gate_error, ensure_ascii=False)
                # На паузе ответ двигает шаг. Вне паузы chain_ask просто спрашивает:
                # так модель уточняет допущения (основания, материалы), не уходя с шага.
                key = self.PAUSE_KEYS.get((state or {}).get("step") or "")

                # импорт здесь: модуль платформы тянет за собой векторы и базу
                from open_webui.tools.builtin import ask_user as builtin_ask_user

                raw = await builtin_ask_user(
                    questions=questions,
                    allow_other=allow_other,
                    timeout_ms=timeout_ms,
                    __event_call__=__event_call__,
                )
                try:
                    parsed = json.loads(raw)
                except Exception:
                    parsed = {"status": "error", "error": str(raw)[:200]}

                if parsed.get("status") != "answered":
                    return json.dumps(
                        {
                            "error": parsed.get("error") or "пользователь не ответил",
                            "status": parsed.get("status"),
                            "hint": "живого клиента нет или карточку закрыли: спроси обычным ask_user "
                            "и дождись ответа — он подхватится при следующем вызове",
                            **self._hint(state or {}),
                        },
                        ensure_ascii=False,
                    )

                pieces = []
                for value in (parsed.get("answers") or {}).values():
                    if isinstance(value, dict):
                        pieces.append(str(value.get("label") or value.get("text") or ""))
                    else:
                        pieces.append(str(value))
                text = "; ".join(piece for piece in pieces if piece)
                if not text:
                    return json.dumps(
                        {"error": "пустой ответ", "hint": "переспроси через chain_ask"},
                        ensure_ascii=False,
                    )

                if not key:
                    return json.dumps(
                        {
                            "status": "answered",
                            "answer": text,
                            "answers": parsed.get("answers") or {},
                            "hint": "учти ответ и продолжай работу этого шага; шаг от вопроса не меняется",
                            **self._hint(state or {}),
                        },
                        ensure_ascii=False,
                    )

                at = _now()
                state["pending_answer"] = {"value": text, "at": at, "call": "chain_ask:%d" % at}
                await self._save_state(session, cid, state)

                # второй проход гейта забирает отложенный ответ и двигает курсор
                state, _ = await self._enter(session, cid, "chain_ask")
                return json.dumps(
                    {
                        "status": "answered",
                        "answer": text,
                        "answers": parsed.get("answers") or {},
                        **self._hint(state or {}),
                    },
                    ensure_ascii=False,
                )
        except Exception as e:
            log.exception("chain_ask error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)


# --- очередь записей ---------------------------------------------------------
# Модель шлёт изменяющие вызовы пачкой в одном ходе, SQLite не держит конкурентную
# запись в одну базу и отвечает "database is locked". Своя очередь на чат снимает
# столкновения без правки форка; повтор в _save_state добивает остатки.

    async def chain_fanout(
        self,
        tasks: list,
        context: str = "",
        chat_id: str = "",
        __chat_id__: str = None,
        __request__=None,
        __user__=None,
        __metadata__=None,
        __message_id__=None,
    ) -> str:
        """
        Запустить несколько суб-агентов РАЗОМ и дождаться всех: один вызов вместо пачки.

        Пачка `delegate_task` в одном ходе идёт по очереди, поэтому узлы раскрываются
        в N раз медленнее. Здесь суб-агенты стартуют одновременно (лимит инстанса —
        `subagents.max_concurrent`), и ход ждёт самый долгий, а не сумму.

        :param tasks: список заданий: строка или {"task": "...", "context": "..."}.
        :param context: общий контекст для всех заданий.
        :return: JSON с отчётами в том же порядке, что и задания
        """
        from open_webui.utils.subagents import delegate

        try:
            if __request__ is None:
                return json.dumps(
                    {"error": "нет контекста запроса", "hint": "запусти суб-агентов обычным delegate_task"},
                    ensure_ascii=False,
                )
            if isinstance(tasks, str):
                try:
                    tasks = json.loads(tasks)
                except Exception:
                    tasks = [tasks]
            if not isinstance(tasks, list) or not tasks:
                return json.dumps(
                    {"error": "нужен непустой список заданий", "hint": 'tasks=[{"task": "..."}]'},
                    ensure_ascii=False,
                )
            if len(tasks) > 12:
                return json.dumps(
                    {"error": "не больше 12 заданий за раз", "hint": "раздели на два вызова"},
                    ensure_ascii=False,
                )
            parent_chat = __chat_id__ or chat_id
            prepared = []
            for item in tasks:
                if isinstance(item, dict):
                    prepared.append((str(item.get("task") or "").strip(), str(item.get("context") or context or "")))
                else:
                    prepared.append((str(item).strip(), context or ""))
            if not all(task for task, _ in prepared):
                return json.dumps({"error": "у каждого задания должен быть текст"}, ensure_ascii=False)

            async def run_one(task_text: str, ctx: str):
                try:
                    return await delegate(
                        task_text,
                        ctx,
                        False,
                        file_ids=None,
                        request=__request__,
                        user_data=__user__ or {},
                        metadata=__metadata__ or {},
                        parent_chat_id=parent_chat,
                        parent_message_id=__message_id__,
                    )
                except Exception as e:  # один упавший суб-агент не должен ронять остальных
                    log.exception("chain_fanout: суб-агент упал")
                    return "Ошибка суб-агента: %s" % e

            started = _now()
            reports = await asyncio.gather(*[run_one(t, c) for t, c in prepared])
            # delegate возвращает не всегда финальный отчёт (иногда первые размышления),
            # поэтому настоящие отчёты читаем из песочницы — всё, что записано после старта
            sandbox = []
            try:
                from open_webui.internal.db import get_async_db

                async with get_async_db() as session:
                    rows = (
                        await session.execute(
                            text(
                                "SELECT name, content, updated_at FROM chain_part "
                                "WHERE chat_id = :cid AND updated_at >= :at ORDER BY updated_at"
                            ),
                            {"cid": parent_chat, "at": started},
                        )
                    ).all()
                    for name, content, _at in rows:
                        sandbox.append(
                            {
                                "name": str(name),
                                "chars": len(str(content or "")),
                                "content": str(content or "")[:2500],
                            }
                        )
            except Exception as e:  # noqa: BLE001
                log.warning("chain_fanout: не удалось прочитать песочницу: %s", e)
            payload = {
                "status": "ok",
                "count": len(reports),
                "reports": [str(r)[:1500] for r in reports],
                "hint": "отчёты суб-агентов сохранены в песочнице; закрывай циклы через cycle_accept",
            }
            if sandbox:
                payload["sandbox"] = sandbox
                payload["hint"] = (
                    "в sandbox — отчёты, которые суб-агенты записали через part_save; "
                    "на них и опирайся при cycle_accept"
                )
            return json.dumps(payload, ensure_ascii=False)
        except Exception as e:
            log.exception("chain_fanout error: %s", e)
            return json.dumps({"error": str(e)}, ensure_ascii=False)


_CHAT_LOCKS: dict = {}

_MUTATING = (
    "state_init",
    "nodes_init",
    "node_add",
    "node_set",
    "node_remove",
    "node_collapse",
    "node_mark_gap",
    "offer_save",
    "candidates_save",
    "cycle_start",
    "cycle_accept",
    "cycle_reject",
    "chain_calc",
    "chain_ask",
    "chain_next",
    "part_save",
)

# Пишущие инструменты, которым гейт шага не нужен по назначению.
# node_collapse меняет только флаг видимости ветки (collapsed), а не данные
# цепочки, поэтому сворачивать дерево можно с любого шага.
UNGATED_BY_DESIGN = {"node_collapse"}


def _lock_for(key: str):
    lock = _CHAT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _CHAT_LOCKS[key] = lock
    return lock


def _serialized(fn):
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        key = str(kwargs.get("chat_id") or kwargs.get("__chat_id__") or "default")
        async with _lock_for(key):
            return await fn(self, *args, **kwargs)

    return wrapper


for _name in _MUTATING:
    if hasattr(Tools, _name):
        setattr(Tools, _name, _serialized(getattr(Tools, _name)))

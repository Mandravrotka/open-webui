"""
title: CAD Analyzer
description: Детерминированный парсинг STEP/IGES. Извлекает имена деталей (декодирование кириллицы), структуру сборки с количеством, плотность и имя материала по КАЖДОЙ детали (факты из файла), габариты, топологию. Тип материала не назначает. Возвращает JSON.
version: 1.1.0
required_open_webui_version: 0.12.0
"""

import inspect
import json
import re
from collections import Counter
from typing import Any, Optional

from pydantic import BaseModel, Field

try:
    from open_webui.models.files import Files as _Files
except Exception:
    _Files = None

MAT_WORDS = (
    "сталь",
    "steel",
    "чугун",
    "алюмин",
    "латун",
    "бронз",
    "медь",
    "титан",
    "полиамид",
    "пластик",
    "abs",
    "капрон",
    "фторопласт",
    "гост",
    "ту ",
    "хгса",
    "40х",
    "30х",
    "20х",
    "12х",
    "ст3",
)


def _hexdec(h: str, w: int) -> str:
    try:
        return bytes.fromhex(h).decode(
            "utf-16-be" if w == 2 else "utf-32-be", errors="replace"
        )
    except Exception:
        return h


def _dec(s: str) -> str:
    s = re.sub(r"\\X2\\([0-9A-Fa-f]+)\\X0\\", lambda m: _hexdec(m.group(1), 2), s)
    s = re.sub(r"\\X4\\([0-9A-Fa-f]+)\\X0\\", lambda m: _hexdec(m.group(1), 4), s)
    s = re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), s)
    return s.replace("''", "'").strip()


def _strings(b: str) -> list[str]:
    return re.findall(r"'((?:[^']|'')*)'", b)


def _refs(b: str) -> list[int]:
    return [int(x) for x in re.findall(r"#(\d+)", b)]


def _entities(text: str) -> dict[int, str]:
    m = re.search(r"\bDATA\s*;(.*?)ENDSEC\s*;", text, re.S | re.I)
    data = m.group(1) if m else text
    out = {}
    for chunk in data.split(";"):
        mm = re.match(r"\s*#(\d+)\s*=\s*(.*)", chunk, re.S)
        if mm:
            out[int(mm.group(1))] = " ".join(mm.group(2).split())
    return out


def _bfs(ents: dict[int, str], start: int, limit: int = 300) -> list[int]:
    seen, stack, out = set(), [start], []
    while stack and len(seen) < limit:
        i = stack.pop()
        if i in seen or i not in ents:
            continue
        seen.add(i)
        out.append(i)
        stack.extend(_refs(ents[i]))
    return out


def _length_cm(ents: dict[int, str]) -> float:
    """Сколько сантиметров в единице длины файла (.MILLI. .METRE. -> 0.1)."""
    table = {"$": 100.0, ".MILLI.": 0.1, ".CENTI.": 1.0, ".DECI.": 10.0, ".KILO.": 100000.0}
    for b in ents.values():
        if "LENGTH_UNIT" in b:
            m = re.search(r"SI_UNIT\(\s*(\$|\.\w+\.)\s*,\s*\.METRE\.", b)
            if m:
                return table.get(m.group(1), 0.1)
    return 0.1


def _density_scale(ents: dict[int, str], unit_id: int, length_cm: float) -> Optional[float]:
    """Множитель пересчёта значения в единице unit_id в г/см³ (например г/мм³ -> 1000)."""
    mass, exp = None, None
    for i in _bfs(ents, unit_id):
        b = ents[i]
        if "MASS_UNIT" in b:
            m = re.search(r"SI_UNIT\(\s*(\$|\.\w+\.)\s*,\s*\.(\w+)\.", b)
            if m:
                pref, unit = m.group(1), m.group(2)
                g = {"GRAM": 1.0, "KILOGRAM": 1000.0}.get(unit)
                if g is not None:
                    if pref == ".KILO.":
                        g *= 1000.0
                    elif pref == ".MILLI.":
                        g /= 1000.0
                    mass = g
        if "DIMENSIONAL_EXPONENTS" in b:
            m = re.search(r"DIMENSIONAL_EXPONENTS\(\s*([\d.]+)\s*,", b)
            if m:
                try:
                    exp = float(m.group(1))
                except Exception:
                    pass
    if mass is None or not exp:
        return None
    return mass / (length_cm**exp)


def _part_material(
    ents: dict[int, str], pd2f: dict[int, int], f2p: dict[int, int], length_cm: float
) -> dict[int, dict]:
    """Материал и плотность КАЖДОЙ детали.

    Цепочка в STEP: PRODUCT (имя детали) <- PRODUCT_DEFINITION_FORMATION <-
    PRODUCT_DEFINITION <- PRODUCT_DEFINITION_SHAPE <- MATERIAL_PROPERTY <-
    MATERIAL_PROPERTY_REPRESENTATION -> REPRESENTATION -> MEASURE_WITH_UNIT (плотность).
    """
    mpr = {}
    for i, b in ents.items():
        if b.startswith("MATERIAL_PROPERTY_REPRESENTATION"):
            r = _refs(b)
            if len(r) >= 2:
                mpr[r[0]] = r[1]

    out: dict[int, dict] = {}
    for i, b in ents.items():
        if not b.startswith("MATERIAL_PROPERTY("):
            continue
        pds_ref = _refs(b)
        if not pds_ref:
            continue
        pd_ref = _refs(ents.get(pds_ref[0], ""))
        if not pd_ref:
            continue
        pd = pd_ref[0]
        rec = out.setdefault(
            pd,
            {"density_g_cm3": None, "density_raw": None, "density_source": None, "material_named": []},
        )
        rec["material_named"] += [
            d for d in (_dec(s) for s in _strings(b)) if d and d.upper() != "NONE"
        ]
        rid = mpr.get(i)
        if rid is None:
            continue
        for j in _bfs(ents, rid):
            bb = ents[j]
            if "MEASURE_WITH_UNIT" not in bb:
                continue
            mm = re.search(r"NUMERIC_MEASURE\(\s*([0-9eE+\-.]+)\s*\)\s*,\s*#(\d+)", bb)
            if not mm:
                continue
            try:
                raw = float(mm.group(1))
            except Exception:
                continue
            uid = int(mm.group(2))
            sc = _density_scale(ents, uid, length_cm)
            if sc is None:
                continue
            dens = raw * sc
            if 0.0 < dens < 30.0:
                rec["density_g_cm3"] = round(dens, 3)
                rec["density_raw"] = raw
                rec["density_source"] = f"MATERIAL_PROPERTY (единица #{uid})"
                break
    return out


def _interpret(d: float) -> dict:
    """Плотность остаётся фактом: тип материала инструмент НЕ назначает.

    Класс материала выводит на этапе анализа модель — как явную гипотезу, которую
    подтверждает пользователь или стандарт. Инструмент даёт только измеренную величину
    и её источник в файле.
    """
    return {
        "density_g_cm3": d,
        "basis": "плотность из файла; тип материала здесь не назначается",
    }


def parse_step(text: str) -> dict:
    ents = _entities(text)
    rep: dict[str, Any] = {"format": "STEP", "ok": bool(ents)}
    hdr = text[:4000]
    fn = re.search(r"FILE_NAME\s*\(\s*'((?:[^']|'')*)'", hdr)
    rep["file_name"] = _dec(fn.group(1)) if fn else ""
    sc = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", hdr)
    rep["schema"] = sc.group(1) if sc else ""
    rep["units_mm"] = bool(re.search(r"\.MILLI\.\s*,\s*\.METRE\.", hdr, re.I))

    products, pd2f, f2p = {}, {}, {}
    for i, b in ents.items():
        if b.startswith("PRODUCT("):
            s = _strings(b)
            products[i] = _dec(s[1]) if len(s) > 1 else (_dec(s[0]) if s else "")
        elif b.startswith("PRODUCT_DEFINITION("):
            r = _refs(b)
            if r:
                pd2f[i] = r[0]
        elif b.startswith("PRODUCT_DEFINITION_FORMATION"):
            r = _refs(b)
            if r:
                f2p[i] = r[-1]

    def pname(pd: int) -> str:
        return products.get(f2p.get(pd2f.get(pd, -1), -1), "")

    nauo = []
    for b in ents.values():
        if b.startswith("NEXT_ASSEMBLY_USAGE_OCCURRENCE"):
            r = _refs(b)
            if len(r) >= 2:
                nauo.append((r[0], r[1]))

    length_cm = _length_cm(ents)
    mat = _part_material(ents, pd2f, f2p, length_cm)

    if nauo:
        cnt, parents, kids = Counter(), set(), set()
        for par, ch in nauo:
            cnt[ch] += 1
            parents.add(par)
            kids.add(ch)
        comps = []
        for pd, q in cnt.most_common():
            item: dict[str, Any] = {"name": pname(pd) or f"#{pd}", "quantity": q}
            m = mat.get(pd) or {}
            if m.get("density_g_cm3") is not None:
                item["density_g_cm3"] = m["density_g_cm3"]
                item["density_raw"] = m["density_raw"]
                item["density_source"] = m["density_source"]
            if m.get("material_named"):
                item["material_named"] = sorted(set(m["material_named"]))
            item["product_definition"] = pd
            comps.append(item)
        roots = [p for p in parents if p not in kids]
        root_pd = roots[0] if roots else (list(parents)[0] if parents else None)
        root_mat = mat.get(root_pd) if root_pd is not None else None
        root_name = (pname(root_pd) or rep["file_name"]) if root_pd is not None else rep["file_name"]
        rep["assembly"] = {
            "is_assembly": True,
            "root": root_name,
            "root_density_g_cm3": (root_mat or {}).get("density_g_cm3"),
            "components": comps,
            "total_instances": sum(cnt.values()),
        }
    else:
        pd0 = next(iter(mat), None)
        nm = next((v for v in products.values() if v), rep["file_name"])
        m = (mat.get(pd0) or {}) if pd0 is not None else {}
        item = {"name": nm, "quantity": 1}
        if m.get("density_g_cm3") is not None:
            item["density_g_cm3"] = m["density_g_cm3"]
            item["density_source"] = m["density_source"]
        rep["assembly"] = {
            "is_assembly": False,
            "root": nm,
            "components": [item],
            "total_instances": 1,
        }

    parts = rep["assembly"]["components"]
    dens_vals = [p["density_g_cm3"] for p in parts if p.get("density_g_cm3") is not None]
    named = sorted({n for m in mat.values() for n in m.get("material_named", [])})
    rep["material_named"] = named

    if dens_vals:
        rep["density_g_cm3"] = sorted(set(dens_vals))
        rep["material_source"] = "MATERIAL_PROPERTY каждой детали (плотность привязана к детали)"
    else:
        dens = set()
        for b in ents.values():
            if "MEASURE_WITH_UNIT" not in b:
                continue
            for m in re.finditer(r"NUMERIC_MEASURE\(\s*([0-9eE+\-.]+)\s*\)", b):
                try:
                    v = float(m.group(1))
                except Exception:
                    continue
                if 0.0004 <= v <= 0.025:
                    dens.add(round(v * 1000, 3))
        rep["density_g_cm3"] = sorted(dens)
        rep["material_source"] = (
            "MATERIAL_PROPERTY не привязан к деталям; плотность взята общей мерой — доверия к привязке нет"
            if dens
            else "материал в файле не найден"
        )

    rep["density_facts"] = [_interpret(d) for d in rep["density_g_cm3"]]
    rep["material_note"] = (
        "Тип материала инструмент не назначает: он сообщает только плотность из файла, её источник и имя "
        "материала, если оно записано в MATERIAL_PROPERTY. Класс материала выводится на этапе анализа как "
        "явная гипотеза и подтверждается пользователем или стандартом."
    )

    rep["parts_source"] = "имена и плотности разобраны детерминированно из структуры сборки STEP"

    pts = []
    for b in ents.values():
        if b.startswith("CARTESIAN_POINT"):
            m = re.search(r"\(\s*([-0-9.eE+,\s]+)\)\s*\)", b)
            if m:
                try:
                    c = [float(x) for x in m.group(1).split(",")]
                    if len(c) == 3:
                        pts.append(c)
                except Exception:
                    pass
    if pts:
        lo = [min(p[i] for p in pts) for i in range(3)]
        hi = [max(p[i] for p in pts) for i in range(3)]
        rep["bbox_mm_approx"] = {
            "min": [round(v, 2) for v in lo],
            "max": [round(v, 2) for v in hi],
            "size": [round(hi[i] - lo[i], 2) for i in range(3)],
        }

    surf, radii = Counter(), []
    for b in ents.values():
        for t in (
            "CYLINDRICAL_SURFACE",
            "CONICAL_SURFACE",
            "TOROIDAL_SURFACE",
            "PLANE",
            "B_SPLINE_SURFACE_WITH_KNOTS",
            "B_SPLINE_SURFACE",
            "SPHERICAL_SURFACE",
        ):
            if b.startswith(t):
                surf[t] += 1
                if t in ("CYLINDRICAL_SURFACE", "CONICAL_SURFACE"):
                    m = re.search(r",\s*([0-9.eE+\-]+)\s*\)", b)
                    if m:
                        try:
                            radii.append(round(float(m.group(1)), 3))
                        except Exception:
                            pass
    rep["topology"] = {
        t: sum(1 for b in ents.values() if b.startswith(t))
        for t in (
            "MANIFOLD_SOLID_BREP",
            "CLOSED_SHELL",
            "ADVANCED_FACE",
            "EDGE_CURVE",
            "VERTEX_POINT",
        )
    }
    rep["surfaces"] = dict(surf)
    rep["radii_mm"] = sorted(set(radii))[:25]
    rep["entities_total"] = len(ents)
    return rep


def parse_iges(text: str) -> dict:
    sec = {k: [] for k in "SGDPT"}
    for ln in text.splitlines():
        if len(ln) >= 73 and ln[72].upper() in sec:
            sec[ln[72].upper()].append(ln)
    rep: dict[str, Any] = {"format": "IGES", "ok": bool(sec["D"])}

    g = "".join(l[:72] for l in sec["G"])
    gs = re.findall(r"\d+H([^,;]+)", g)
    rep["product_name"] = gs[0].strip() if gs else ""
    rep["units_mm"] = bool(re.search(r"\b2HMM\b", g, re.I))

    types, de = Counter(), []
    for k in range(0, len(sec["D"]) - 1, 2):
        try:
            t = int(sec["D"][k][0:8])
            pd = int(sec["D"][k][8:16])
        except Exception:
            continue
        types[t] += 1
        de.append((t, pd))
    rep["entity_counts"] = dict(types.most_common(20))
    rep["topology"] = {
        "solids_186": types.get(186, 0),
        "shells_514": types.get(514, 0),
        "faces_510": types.get(510, 0),
        "loops_508": types.get(508, 0),
        "edges_504": types.get(504, 0),
        "vertices_502": types.get(502, 0),
    }

    params: dict[int, str] = {}
    for ln in sec["P"]:
        try:
            p = int(ln[64:72])
        except Exception:
            continue
        params[p] = params.get(p, "") + ln[:64]

    nums = []
    for t, pd in de:
        if t == 502:
            for tok in params.get(pd, "").split(","):
                try:
                    nums.append(float(tok.strip().rstrip(";")))
                except Exception:
                    pass
    if len(nums) >= 3:
        xyz = [nums[i : i + 3] for i in range(0, len(nums) - 2, 3)]
        lo = [min(p[i] for p in xyz) for i in range(3)]
        hi = [max(p[i] for p in xyz) for i in range(3)]
        rep["bbox_mm_exact"] = {
            "min": [round(v, 2) for v in lo],
            "max": [round(v, 2) for v in hi],
            "size": [round(hi[i] - lo[i], 2) for i in range(3)],
        }

    notes = []
    for t, pd in de:
        if t in (406, 212):
            notes += [
                s.strip() for s in re.findall(r"\d+H([^,;]+)", params.get(pd, ""))
            ]
    rep["notes"] = notes[:20]
    rep["material_named"] = [n for n in notes if any(w in n.lower() for w in MAT_WORDS)]
    rep["material_absent"] = not rep["material_named"]
    rep["color_314_present"] = types.get(314, 0) > 0
    rep["note"] = (
        "Материал в IGES штатно не хранится; проверены 406 Property и 212 General Note. "
        "Цвет 314 — НЕ материал."
    )
    rep["assembly"] = {
        "is_assembly": False,
        "root": rep["product_name"],
        "components": [{"name": rep["product_name"] or "изделие", "quantity": 1}],
        "total_instances": 1,
    }
    return rep


class Tools:
    class Valves(BaseModel):
        max_read_mb: int = Field(default=20, ge=1, le=200)

    def __init__(self):
        self.valves = self.Valves()

    async def cad_analyzer(self, file_id: str, filename: str = "") -> str:
        """
        Детерминированно разобрать CAD-файл (STEP или IGES) и вернуть JSON-отчёт.

        Плотность и имя материала возвращаются как факты из файла, привязанные к каждой детали. Тип материала инструмент не назначает — это делается на этапе анализа как гипотеза.

        :param file_id: ID файла в Open WebUI (из приложенных файлов).
        :param filename: Имя файла с расширением, например Propeller3.stp.
        :return: JSON-строка с полями assembly, parts, material_summary, density_facts, bbox, topology.
        """
        if _Files is None:
            return json.dumps(
                {"ok": False, "error": "Files недоступен"}, ensure_ascii=False
            )
        try:
            fo = _Files.get_file_by_id(file_id)
            if inspect.isawaitable(fo):
                fo = await fo
            if fo is None:
                return json.dumps(
                    {"ok": False, "error": "файл не найден"}, ensure_ascii=False
                )

            name = filename or getattr(fo, "filename", "") or ""
            text = None
            path = getattr(fo, "path", None)
            if path:
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as fh:
                        text = fh.read(self.valves.max_read_mb * 1024 * 1024)
                except Exception:
                    text = None
            if not text:
                data = getattr(fo, "data", None) or {}
                text = data.get("content") or ""
            if not text:
                return json.dumps(
                    {"ok": False, "error": "содержимое недоступно"}, ensure_ascii=False
                )

            ext = name.lower().rsplit(".", 1)[-1]
            if ext in ("stp", "step"):
                rep = parse_step(text)
            elif ext in ("igs", "iges"):
                rep = parse_iges(text)
            else:
                head = text[:2000]
                rep = (
                    parse_step(text)
                    if "ISO-10303" in head or "FILE_SCHEMA" in head
                    else parse_iges(text)
                )

            # Материал по каждой детали — одной строкой, чтобы не потерялось в отчёте.
            parts = (rep.get("assembly") or {}).get("components") or []
            rep["material_summary"] = [
                (
                    f"{p.get('name')} ×{p.get('quantity')}: плотность {p.get('density_g_cm3')} г/см³ "
                    f"(источник: {p.get('density_source')}); марка в файле не названа"
                    if p.get("density_g_cm3") is not None
                    else f"{p.get('name')} ×{p.get('quantity')}: плотность в файле не указана"
                )
                for p in parts
            ]

            rep["source_file"] = name
            rep["file_id"] = str(file_id)
            return json.dumps(rep, ensure_ascii=False)
        except Exception as e:
            return json.dumps(
                {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
            )

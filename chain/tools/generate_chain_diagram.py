"""
title: Cooperation Chain Visualizer (D3.js Pro)
description: Renders cooperation chain as a professional interactive pipeline diagram (D3.js) in Open WebUI design language. Full-height, draggable nodes, zoom/pan, dark mode.
version: 3.0.0
required_open_webui_version: 0.12.0
"""

import json
import logging
import time
import re
import html
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field
from fastapi.responses import HTMLResponse

log = logging.getLogger(__name__)


def _html_response(page: str, message: str = "") -> tuple:
    """HTML уходит в iframe, модели возвращается короткий контекст.

    Без заголовка Content-Disposition: inline фронтенд печатает HTML как текст.
    """
    response = HTMLResponse(content=page, headers={"Content-Disposition": "inline"})
    context = {
        "status": "success",
        "code": "ui_component",
        "message": message
        or "Схема цепочки показана пользователю. Не пересказывай её — дай короткий вывод в пять строк.",
    }
    return response, context


def _script_json(value: Any) -> str:
    """JSON, который не может закрыть <script>."""
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


CSS = r"""
:root{
  --bg:#ffffff; --card:#ffffff; --soft:#f5f5f5; --text:#171717; --muted:#6b6b6b;
  --line:rgba(0,0,0,.09); --link:#d4d4d4; --dot:rgba(0,0,0,.07);
  --shadow:0 1px 2px rgba(0,0,0,.06); --shadow-hover:0 6px 16px rgba(0,0,0,.12);
  color-scheme:light;
}
:root.dark{
  --bg:#171717; --card:#1e1e1e; --soft:#262626; --text:#ececec; --muted:#9b9b9b;
  --line:rgba(255,255,255,.10); --link:#404040; --dot:rgba(255,255,255,.06);
  --shadow:0 1px 2px rgba(0,0,0,.4); --shadow-hover:0 6px 16px rgba(0,0,0,.5);
  color-scheme:dark;
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{height:auto;min-height:800px;overflow:auto}
#app{min-height:500px}
#stage{min-height:380px}
body{
  font:14px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  background:var(--bg); color:var(--text);
}
#app{display:flex;flex-direction:column;height:100%}
header{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:12px 16px;border-bottom:1px solid var(--line);flex:none;
}
.t{display:flex;align-items:center;gap:10px;min-width:0}
h1{font-size:15px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mode{
  flex:none;font-size:11px;font-weight:600;padding:3px 10px;border-radius:999px;
  background:var(--soft);border:1px solid var(--line);color:var(--muted);
}
.chips{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.chip{
  display:flex;align-items:center;gap:6px;font-size:12px;font-weight:600;
  padding:4px 10px;border-radius:8px;background:var(--soft);
  border:1px solid var(--line);color:var(--text);white-space:nowrap;
}
.chip .ic{font-size:12px;opacity:.85}
.chip .sub{font-weight:500;color:var(--muted);font-size:11px}
#stage{
  position:relative;flex:1;min-height:0;
  background-image:radial-gradient(var(--dot) 1px,transparent 1px);
  background-size:22px 22px;
}
#graph{width:100%;height:100%;display:block;cursor:grab}
#graph:active{cursor:grabbing}
/* --- узлы --- */
g.node{cursor:pointer}
g.node .card{
  fill:var(--card);stroke:var(--line);stroke-width:1;
  filter:drop-shadow(var(--shadow));transition:stroke .15s;
}
g.node.hover .card{stroke:var(--acc);filter:drop-shadow(var(--shadow-hover))}
g.node .badge{fill:var(--acc-soft);stroke:var(--acc);stroke-width:1.2}
g.node .badge-text{fill:var(--acc);font-size:10px;font-weight:700;letter-spacing:.02em}
g.node .ent{fill:var(--text);font-size:12px;font-weight:600}
g.node .op{fill:var(--muted);font-size:10.5px}
g.node .cost{fill:var(--text);font-size:11px;font-weight:600}
g.node .time{fill:var(--muted);font-size:10px}
g.node.total .card{stroke-dasharray:4 3}
/* --- связи --- */
path.base{fill:none;stroke:var(--link);stroke-width:1.6}
path.flow{fill:none;stroke-width:1.6;opacity:.5;stroke-dasharray:2 8;animation:flow 1.1s linear infinite}
@keyframes flow{to{stroke-dashoffset:-10}}
#arrow path{fill:var(--link)}
g.llabel rect{fill:var(--card);stroke:var(--line)}
g.llabel text{fill:var(--muted);font-size:10px;font-weight:500}
/* --- оверлеи --- */
.zoomctl{position:absolute;top:12px;right:12px;display:flex;flex-direction:column;gap:6px}
.zbtn{
  width:32px;height:32px;border:1px solid var(--line);border-radius:8px;
  background:var(--card);color:var(--muted);cursor:pointer;font-size:15px;
  display:flex;align-items:center;justify-content:center;box-shadow:var(--shadow);
  transition:background .15s,color .15s;
}
.zbtn:hover{background:var(--soft);color:var(--text)}
.legend{
  position:absolute;left:12px;bottom:12px;display:flex;gap:14px;align-items:center;
  padding:7px 12px;border:1px solid var(--line);border-radius:10px;
  background:var(--card);box-shadow:var(--shadow);font-size:11px;color:var(--muted);
}
.legend .li{display:flex;align-items:center;gap:6px}
.legend .sw{width:10px;height:10px;border-radius:3px}
.hint{
  position:absolute;right:12px;bottom:12px;font-size:11px;color:var(--muted);
  padding:6px 10px;border:1px solid var(--line);border-radius:10px;
  background:var(--card);box-shadow:var(--shadow);
}
#tooltip{
  position:absolute;pointer-events:none;opacity:0;transition:opacity .12s;
  background:#111827;color:#f9fafb;border-radius:10px;padding:10px 12px;
  font-size:12px;line-height:1.5;max-width:280px;box-shadow:0 8px 24px rgba(0,0,0,.35);
  z-index:50;
}
:root.dark #tooltip{background:#f9fafb;color:#111827}
#tooltip.on{opacity:1}
#tooltip h4{font-size:12px;font-weight:700;margin-bottom:4px}
#tooltip .r{display:flex;justify-content:space-between;gap:14px}
#tooltip .k{opacity:.65}
"""

JS = r"""
(function(){
'use strict';
var META=__META__, NODES=__NODES__, LINKS=__LINKS__;

/* --- защита от пустых данных и незагруженного D3 --- */
if(typeof d3==='undefined'){
  document.getElementById('stage').innerHTML='<div style="padding:40px;color:#dc2626;font-size:14px">⚠️ Не удалось загрузить библиотеку D3.js (возможно, заблокирована CSP). Попробуйте перезагрузить страницу.</div>';
  return;
}
if(!Array.isArray(NODES)||!NODES.length){
  document.getElementById('stage').innerHTML='<div style="padding:40px;color:#dc2626;font-size:14px">⚠️ Нет данных для визуализации цепочки.</div>';
  return;
}
console.log('[chain-diagram] NODES='+NODES.length+', LINKS='+LINKS.length);
var COLORS={internal:'#10b981',external:'#3b82f6',total:'#f59e0b'};
var NW=380, NH=76, GY=110;

function rgba(hex,a){
  var m=/^#([0-9a-f]{6})$/i.exec(hex); if(!m) return hex;
  var n=parseInt(m[1],16);
  return 'rgba('+(n>>16&255)+','+(n>>8&255)+','+(n&255)+','+a+')';
}
function trunc(s,n){ s=String(s==null?'':s); return s.length>n? s.slice(0,n-1)+'…':s; }
function money(v){ return Number(v||0).toLocaleString('ru-RU')+' ₽'; }

/* ---- тема Open WebUI ---- */
var scheme=window.matchMedia?matchMedia('(prefers-color-scheme: dark)'):null;
function parentDark(){
  try{ var c=parent.document.documentElement.classList;
    return c.contains('dark')?true:(c.contains('light')?false:null); }catch(e){ return null; }
}
function isDark(){ var p=parentDark(); return p===null?!!(scheme&&scheme.matches):p; }
function applyTheme(){ document.documentElement.classList.toggle('dark',isDark()); }
applyTheme();
try{
  new MutationObserver(applyTheme).observe(parent.document.documentElement,{attributes:true,attributeFilter:['class']});
}catch(e){}
if(scheme&&scheme.addEventListener) scheme.addEventListener('change',applyTheme);

/* ---- высота: запрашиваем у родительского iframe максимум ---- */
var TARGET=(function(){
  /* высоту задаём по содержимому: iframe в чате растягивается под неё */
  var n=Array.isArray(__NODES__)?__NODES__.length:6;
  var need=190 + n*(96+120);  /* header + узлы с промежутками */
  return Math.max(620, Math.min(need, 1600));
})();
var appEl=document.getElementById('app');
appEl.style.height=TARGET+'px';

var lastH=0;
function report(){
  var h=Math.ceil(document.documentElement.getBoundingClientRect().height);
  if(h&&h!==lastH){ lastH=h;
    try{ parent.postMessage({type:'iframe:height',height:h},'*'); }catch(e){}
  }
}
/* шлём несколько раз: слушатель родителя мог подключиться позже нас */
[0,100,300,800,1600].forEach(function(t){ setTimeout(report,t); });

/* родитель изменил высоту iframe (или ограничил её) — вписываемся без прокрутки */
function clampToViewport(){
  appEl.style.height=TARGET+'px';
  size(); fit(); report();
}
window.addEventListener('resize',clampToViewport);

if(window.ResizeObserver){
  new ResizeObserver(function(){ report(); }).observe(document.body);
  new ResizeObserver(function(){ size(); fit(); }).observe(document.getElementById('stage'));
}
window.addEventListener('load',function(){ size(); fit(); report(); });
console.log('[chain-diagram] TARGET='+TARGET+' inner='+window.innerHeight);

/* ---- разметка пайплайна (вертикальная) ---- */
var stage=document.getElementById('stage');
var canvasW=Math.max(stage.clientWidth||600, 420);
var centerX=(canvasW-NW)/2;
NODES.forEach(function(n,i){ n.x=centerX; n.y=40+i*(NH+GY); });
var byId={}; NODES.forEach(function(n){ byId[n.id]=n; });
LINKS.forEach(function(l){ l.s=byId[l.source]; l.t=byId[l.target]; });

var stage=document.getElementById('stage');
var svg=d3.select('#graph');
var W=stage.clientWidth, H=stage.clientHeight;

var g=svg.append('g');
var zoom=d3.zoom().scaleExtent([0.25,2.5]).on('zoom',function(ev){ g.attr('transform',ev.transform); });
svg.call(zoom);

svg.append('defs').append('marker')
  .attr('id','arrow').attr('viewBox','0 -5 10 10')
  .attr('refX',9).attr('refY',0).attr('markerWidth',7).attr('markerHeight',7)
  .attr('orient','auto').append('path').attr('d','M0,-4.5L10,0L0,4.5');

var gLinks=g.append('g'), gFlow=g.append('g'), gLabels=g.append('g'), gNodes=g.append('g');

function pathFor(d){
  var sx=d.s.x+NW/2, sy=d.s.y+NH;   /* низ источника (по центру) */
  var tx=d.t.x+NW/2, ty=d.t.y;       /* верх приёмника (по центру) */
  var my=(sy+ty)/2;                    /* точка изгиба */
  return 'M'+sx+','+sy+' C'+sx+','+my+' '+tx+','+my+' '+tx+','+ty;
}

/* связи */
gLinks.selectAll('path').data(LINKS).join('path')
  .attr('class','base').attr('marker-end','url(#arrow)');
if(META.show_logistics!==false){
  gFlow.selectAll('path').data(LINKS).join('path')
    .attr('class','flow')
    .style('stroke',function(d){ return COLORS[d.s.group]; });
}

/* метки логистики */
var ll=null;
function cityOf(ent){
  var m=/\(\s*г\.\s*([^)]+?)\s*\)/.exec(ent||'');
  if(m) return m[1].trim();
  m=/\bг\.\s*([А-Яа-яA-Za-zЁё\- ]+)/.exec(ent||'');
  return m? m[1].trim().replace(/[,"]$/,'') : '';
}
function linkLabel(d){
  var a=cityOf(d.s.enterprise), b=cityOf(d.t.enterprise);
  var route=(a&&b&&a!==b)?(a+' → '+b):(a||b||'');
  var rest=(d.logistics||'').trim();
  if(route&&rest) return route+' · '+rest;
  return route||rest||'';
}
if(META.show_logistics!==false){
  ll=gLabels.selectAll('g').data(LINKS.filter(function(d){return linkLabel(d);})).join('g')
    .attr('class','llabel');
  ll.append('rect').attr('rx',9).attr('height',18);
  ll.append('text').attr('text-anchor','middle').attr('y',3.5)
    .text(function(d){ return linkLabel(d); });
  ll.each(function(){
    var t=d3.select(this).select('text');
    var w=t.node().getComputedTextLength()+16;
    d3.select(this).select('rect').attr('x',-w/2).attr('y',-9).attr('width',w);
  });
}

/* узлы-карточки */
var node=gNodes.selectAll('g').data(NODES).join('g')
  .attr('class',function(d){ return 'node'+(d.group==='total'?' total':''); })
  .attr('style',function(d){
    var c=COLORS[d.group];
    return '--acc:'+c+';--acc-soft:'+rgba(c, isDark()?0.18:0.10);
  });

node.append('rect').attr('class','card').attr('width',NW).attr('height',NH).attr('rx',12);
node.append('circle').attr('class','badge').attr('cx',26).attr('cy',NH/2).attr('r',15);
node.append('text').attr('class','badge-text').attr('x',26).attr('y',NH/2+3.5)
  .attr('text-anchor','middle')
  .text(function(d){ return d.group==='total'?'Σ':trunc(d.number,4); });
node.append('text').attr('class','ent').attr('x',50).attr('y',24)
  .text(function(d){ return trunc(d.enterprise||'—',36); });
node.append('text').attr('class','op').attr('x',50).attr('y',42)
  .text(function(d){ return trunc(d.operation,44); });
if(META.show_costs!==false){
  node.append('text').attr('class','cost').attr('x',NW-14).attr('y',24)
    .attr('text-anchor','end').text(function(d){ return money(d.cost_rub); });
  node.append('text').attr('class','time').attr('x',NW-14).attr('y',42)
    .attr('text-anchor','end').text(function(d){ return d.time_days+' дн.'; });
}

function refresh(){
  gLinks.selectAll('path').attr('d',pathFor);
  gFlow.selectAll('path').attr('d',pathFor);
if(ll) ll.attr('transform',function(d){
  var sx=d.s.x+NW/2, sy=d.s.y+NH;
  var tx=d.t.x+NW/2, ty=d.t.y;
  return 'translate('+((sx+tx)/2)+','+((sy+ty)/2)+')';
});
  gNodes.selectAll('g.node').attr('transform',function(d){ return 'translate('+d.x+','+d.y+')'; });
}
refresh();

/* drag узлов */
node.call(d3.drag().on('drag',function(ev,d){ d.x=ev.x; d.y=ev.y; refresh(); }));

/* тултип */
var tip=document.getElementById('tooltip');
node.on('mouseenter',function(ev,d){
  d3.select(this).classed('hover',true);
  tip.innerHTML='<h4>'+ (d.group==='total'?'Итоговые метрики':('Операция '+d.number)) +'</h4>'
    +'<div class="r"><span class="k">Предприятие</span><span>'+ (d.enterprise||'—') +'</span></div>'
    +'<div class="r"><span class="k">Операция</span><span>'+ trunc(d.operation,40) +'</span></div>'
    +'<div class="r"><span class="k">Оборудование</span><span>'+ trunc(d.equipment||'—',40) +'</span></div>'
    +'<div class="r"><span class="k">Срок</span><span>'+ d.time_days +' дн.</span></div>'
    +'<div class="r"><span class="k">Стоимость</span><span>'+ money(d.cost_rub) +'</span></div>';
  tip.classList.add('on');
}).on('mousemove',function(ev){
  var p=d3.pointer(ev,stage);
  var x=Math.min(p[0]+14, stage.clientWidth-290);
  var y=Math.min(p[1]+14, stage.clientHeight-150);
  tip.style.left=x+'px'; tip.style.top=y+'px';
}).on('mouseleave',function(){
  d3.select(this).classed('hover',false);
  tip.classList.remove('on');
});

/* zoom-to-fit */
function fit(){
  W=stage.clientWidth; H=stage.clientHeight;
  var b=g.node().getBBox();
  if(!b.width||!b.height) return;
  /* масштаб по ширине холста (а не по высоте) — камера ближе примерно в 2.5 раза */
  var s=Math.min(1.2, 0.92*(W/b.width));
  var tx=(W-s*b.width)/2 - s*b.x;
  var ty=16 - s*b.y;   /* показываем начало цепочки сверху */
  svg.transition().duration(450).call(zoom.transform, d3.zoomIdentity.translate(tx,ty).scale(s));
}
function size(){ W=stage.clientWidth; H=stage.clientHeight; }
size(); fit(); report();

window.zoomIn=function(){ svg.transition().duration(250).call(zoom.scaleBy,1.3); };
window.zoomOut=function(){ svg.transition().duration(250).call(zoom.scaleBy,0.75); };
window.zoomFit=fit;
})();
"""

PAGE = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Кооперационная цепочка</title>
<script src="https://d3js.org/d3.v7.min.js"></script>
<style>__CSS__</style>
</head>
<body>
<div id="app">
  <header>
    <div class="t">
      <h1>🏭 Кооперационная цепочка</h1>
      <span class="mode">__MODE__</span>
    </div>
    <div class="chips">__CHIPS__</div>
  </header>
  <div id="stage">
    <svg id="graph"></svg>
    <div class="zoomctl">
      <button class="zbtn" onclick="zoomIn()" title="Приблизить">+</button>
      <button class="zbtn" onclick="zoomOut()" title="Отдалить">−</button>
      <button class="zbtn" onclick="zoomFit()" title="Вписать">⤢</button>
    </div>
    <div class="legend">
      <span class="li"><span class="sw" style="background:#10b981"></span>Внутреннее</span>
      <span class="li"><span class="sw" style="background:#3b82f6"></span>Подрядчики</span>
      <span class="li"><span class="sw" style="background:#f59e0b"></span>Итого</span>
    </div>
    <div class="hint">Колесо — масштаб · фон — перемещение · узлы можно перетаскивать</div>
    <div id="tooltip"></div>
  </div>
</div>
<script>__JS__</script>
</body>
</html>
"""


class Tools:
    class Valves(BaseModel):
        show_logistics: bool = Field(
            default=True,
            description="Show logistics pills (distance, time, cost) on the links between stages.",
        )
        show_costs: bool = Field(
            default=True, description="Show cost and duration on each node card."
        )

    def __init__(self):
        self.valves = self.Valves()

    async def generate_chain_diagram(
        self,
        operations: Any = "",
        mode: str = "customer",
        internal_enterprises: str = "",
        __chat_id__: str = None,
    ) -> HTMLResponse:
        """
        Render an interactive cooperation-chain pipeline diagram.

        :param operations: JSON string OR list of operations. Each: {"number":"005","name":"Заготовка","equipment":"Пресс","time_days":2,"cost_rub":30000,"enterprise":"Завод А","is_internal":false,"logistics":"150 км, 1 дн., 5 000 ₽"}
        Дерево и итоги берутся из состояния: список операций передавать не нужно.

        :param operations: Необязательно. Если передан массив операций — строится плоская схема (старый режим).
        :param mode: "customer" or "participant"
        :param internal_enterprises: Собственные предприятия через запятую (режим участника).
        :param internal_enterprises: Comma-separated internal enterprise names
        :return: Embedded full-height interactive diagram
        """
        # 1) дерево из состояния — основной режим
        if not operations or (isinstance(operations, str) and not operations.strip()):
            if __chat_id__:
                try:
                    page = await _tree_page(__chat_id__, mode)
                    if page:
                        return _html_response(page)
                except Exception as e:  # noqa: BLE001
                    log.warning("tree page failed: %s", e)
            return _html_response(_empty_page(), 'Схема пуста: дерево ещё не построено')

        ops_list = self._safe_parse_operations(operations)
        if ops_list is None:
            return HTMLResponse(
                content=(
                    '<div style="padding:20px;font-family:system-ui;color:#dc2626">'
                    "<h3>❌ Ошибка парсинга операций</h3>"
                    f'<pre style="background:#f3f4f6;padding:12px;border-radius:6px;overflow:auto">{html.escape(str(operations)[:400])}</pre>'
                    "</div>"
                ),
                headers={"Content-Disposition": "inline"},
            )

        internal_list = [
            e.strip().strip('"').strip("'")
            for e in internal_enterprises.split(",")
            if e.strip()
        ]

        nodes, links = [], []
        for i, op in enumerate(ops_list):
            enterprise = str(op.get("enterprise", "Неизвестно")).strip('"').strip("'")
            is_internal = (
                bool(op.get("is_internal", False)) or enterprise in internal_list
            )
            nodes.append(
                {
                    "id": f"n{i}",
                    "number": str(op.get("number", "")),
                    "enterprise": enterprise,
                    "operation": str(op.get("name", "")),
                    "equipment": str(op.get("equipment", "")),
                    "time_days": int(op.get("time_days", 0) or 0),
                    "cost_rub": int(op.get("cost_rub", 0) or 0),
                    "group": "internal" if is_internal else "external",
                }
            )
            if i > 0:
                links.append(
                    {
                        "source": f"n{i-1}",
                        "target": f"n{i}",
                        "logistics": str(op.get("logistics", "") or ""),
                    }
                )

        total_cost = sum(n["cost_rub"] for n in nodes)
        total_time = sum(n["time_days"] for n in nodes)
        logistics_cost = sum(
            int(op.get("logistics_cost_rub", 0) or 0) for op in ops_list
        )

        nodes.append(
            {
                "id": "ntotal",
                "number": "",
                "enterprise": "ИТОГО",
                "operation": "Кооперационная цепочка",
                "equipment": "",
                "time_days": total_time,
                "cost_rub": total_cost,
                "group": "total",
            }
        )
        if ops_list:
            links.append(
                {"source": f"n{len(ops_list)-1}", "target": "ntotal", "logistics": ""}
            )

        meta = {
            "show_logistics": self.valves.show_logistics,
            "show_costs": self.valves.show_costs,
        }

        mode_text = (
            "Участник цепочки" if mode == "participant" else "Сторонний заказчик"
        )
        chips = (
            f'<span class="chip"><span class="ic">💰</span>{total_cost:,} ₽</span>'
            f'<span class="chip"><span class="ic">⏱</span>{total_time} дн.</span>'
        )
        if logistics_cost:
            chips += f'<span class="chip"><span class="ic">🚚</span>{logistics_cost:,} ₽</span>'
        chips += f'<span class="chip"><span class="ic">📋</span>{len(ops_list)} <span class="sub">этапов</span></span>'

        page = (
            PAGE.replace("__CSS__", CSS)
            .replace("__MODE__", html.escape(mode_text))
            .replace("__CHIPS__", chips)
            .replace("__JS__", JS)  # ← сначала вставляем JS
            .replace(
                "__META__", _script_json(meta)
            )  # ← теперь плейсхолдеры внутри JS доступны
            .replace("__NODES__", _script_json(nodes))
            .replace("__LINKS__", _script_json(links))
        )

        return HTMLResponse(content=page, headers={"Content-Disposition": "inline"})

    def _safe_parse_operations(self, operations: Any) -> Optional[List[Dict]]:
        """Агрессивный парсер: list / dict / str / экранированные строки."""
        if isinstance(operations, list) and all(
            isinstance(op, dict) for op in operations
        ):
            return operations
        if isinstance(operations, dict):
            for key in ("operations", "ops", "data", "items"):
                if key in operations:
                    return self._safe_parse_operations(operations[key])
            if "number" in operations or "name" in operations:
                return [operations]
            return None
        if isinstance(operations, str):
            text = operations.strip()
            for candidate in (text,):
                try:
                    res = json.loads(candidate)
                    if isinstance(res, list):
                        return res
                    if isinstance(res, dict):
                        return [res]
                except Exception:
                    pass
            if text.startswith('"') and text.endswith('"'):
                unq = text[1:-1].replace('\\"', '"')
                try:
                    res = json.loads(unq)
                    if isinstance(res, list):
                        return res
                except Exception:
                    pass
            m = re.search(r"\[.*\]", text, re.DOTALL)
            if m:
                for variant in (m.group(0), m.group(0).replace("'", '"')):
                    try:
                        res = json.loads(variant)
                        if isinstance(res, list):
                            return res
                    except Exception:
                        pass
            objs = re.findall(r"\{[^{}]+\}", text)
            parsed = []
            for o in objs:
                for variant in (o, o.replace("'", '"')):
                    try:
                        d = json.loads(variant)
                        if isinstance(d, dict):
                            parsed.append(d)
                        break
                    except Exception:
                        continue
            if parsed:
                return parsed
        return None

# --- схема дерева (из состояния) ---------------------------------------------

TREE_CSS = """
:root{--bg:#ffffff;--fg:#111827;--muted:#6b7280;--line:#d1d5db;--card:#f9fafb;
--buy:#2563eb;--make:#7c3aed;--gap:#dc2626;--open:#6b7280;--good:#059669}
@media (prefers-color-scheme: dark){:root{--bg:#0f1115;--fg:#e5e7eb;--muted:#9ca3af;
--line:#374151;--card:#171a21;--buy:#60a5fa;--make:#a78bfa;--gap:#f87171;--open:#9ca3af;--good:#34d399}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:1020px;margin:0 auto;padding:18px}
h1{font-size:19px;margin:0 0 4px}
.sub{color:var(--muted);font-size:13px;margin-bottom:14px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.chip{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:5px 12px;font-size:13px}
.chip b{font-weight:600}
.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:var(--muted);margin-bottom:14px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px}
ul.tree{list-style:none;margin:6px 0 2px;padding-left:26px;border-left:1px dashed var(--line)}
ul.tree.root{padding-left:0;border-left:none}
li{margin:14px 0;position:relative}
li:before{content:"";position:absolute;left:-26px;top:22px;width:16px;border-top:1px dashed var(--line)}
.card{border:1px solid var(--line);background:var(--card);border-radius:12px;padding:13px 16px;cursor:pointer;transition:border-color .15s,transform .15s}
.card:hover{border-color:var(--fg);transform:translateX(2px)}
.tw{display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;margin-right:2px;
padding:0;border:0;background:transparent;color:var(--muted);cursor:pointer;align-self:center}
.tw svg{width:12px;height:12px;transition:transform .15s}
.tw:hover{color:var(--fg)}
li.collapsed > ul.tree{display:none}
li.collapsed .tw svg{transform:rotate(-90deg)}
.foot{margin-top:16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.btn{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:8px;padding:6px 12px;font-size:12px;cursor:pointer}
.btn:hover{border-color:var(--fg)}
.hint{color:var(--muted);font-size:12px}
.top{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.name{font-weight:600;font-size:16px}
.qty{color:var(--muted);font-size:13px}
.badge{font-size:12px;padding:2px 9px;border-radius:999px;border:1px solid currentColor}
.b-buy{color:var(--buy)}.b-make{color:var(--make)}.b-gap{color:var(--gap)}.b-open{color:var(--open)}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:7px;overflow:hidden;align-self:center}
.seg button{border:0;background:transparent;color:var(--muted);font:inherit;font-size:11.5px;padding:2px 9px;cursor:pointer}
.seg button.on{background:rgba(37,99,235,.16);color:var(--fg);font-weight:600}
.seg button[disabled]{opacity:.32;cursor:not-allowed}
.cmp-chip{font-size:11.5px;padding:1px 7px;border-radius:999px;border:1px solid var(--line);
color:var(--muted);white-space:nowrap;font-variant-numeric:tabular-nums}
.cmp-chip.buy{color:var(--buy);border-color:var(--buy)}
.cmp-chip.make{color:var(--make);border-color:var(--make)}
.money{margin-left:auto;font-variant-numeric:tabular-nums;font-size:13px;color:var(--muted);white-space:nowrap}
.money b{color:var(--fg)}
.card.inside{opacity:.5}
.card.preview{border-style:dashed}
.badge.preview{border-style:dashed}
.detail{color:var(--muted);font-size:13px;margin-top:6px}
.detail b{color:var(--fg);font-weight:600}
.cmp{margin-top:6px;font-size:12px}
.cmp span{padding:1px 8px;border-radius:6px;background:rgba(5,150,105,.12);color:var(--good)}
.cmp span.buywin{background:rgba(37,99,235,.12);color:var(--buy)}
.coll{font-size:11px;color:var(--muted);font-style:italic}
.empty{color:var(--muted);padding:24px 0}
"""


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


def _money(value) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(value)
    except Exception:
        return _esc(value)
    text = f"{number:,.0f}".replace(",", " ")
    return f"{text} ₽"


def _days(value) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(value)
    except Exception:
        return _esc(value)
    if abs(number - round(number)) < 0.05:
        return f"{int(round(number))} дн."
    return f"{number:.1f} дн."


def _empty_page() -> str:
    return (
        "<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        "<title>Кооперационная цепочка</title><style>" + TREE_CSS + "</style></head><body>"
        "<div class=\"wrap\"><h1>Цепочка ещё не построена</h1>"
        "<div class=\"empty\">Дерево в состоянии пустое. Сначала nodes_init (изделие), затем разбиение "
        "или поиск предложений — после этого схема появится здесь сама.</div></div></body></html>"
    )


async def _root_chat(chat_id: str) -> str:
    """Подняться до родительского чата: суб-агент работает в своём."""
    try:
        from open_webui.internal.db import get_async_db
        from sqlalchemy import text

        cid = chat_id
        async with get_async_db() as session:
            for _ in range(6):
                row = (
                    await session.execute(text("SELECT meta FROM chat WHERE id = :cid"), {"cid": cid})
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
        return cid
    except Exception:
        return chat_id


async def _tree_page(chat_id: str, mode: str = "customer") -> Optional[str]:
    """Схема дерева: узлы, предложения, состояния и итог расчёта из состояния."""
    from open_webui.internal.db import get_async_db
    from sqlalchemy import text

    cid = await _root_chat(chat_id)
    async with get_async_db() as session:
        has = (
            await session.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='chain_node'")
            )
        ).first()
        if not has:
            return None
        cols = {str(c[1]) for c in (await session.execute(text("PRAGMA table_info(chain_node)"))).all()}
        verified_col = ", verified" if "verified" in cols else ", 0 AS verified"
        rows = (
            await session.execute(
                text(
                    "SELECT id, parent_id, item, qty, unit, kind, state, route, note, ord, collapsed"
                    + verified_col
                    + (", weight_kg" if "weight_kg" in cols else ", NULL AS weight_kg")
                    + " FROM chain_node WHERE chat_id = :cid"
                ),
                {"cid": cid},
            )
        ).mappings().all()
        if not rows:
            return None
        # первый экран: показываем только изделие, состав ещё не раскрыт пользователю
        try:
            st_row = (
                await session.execute(
                    text("SELECT state FROM chain_state WHERE chat_id = :cid"), {"cid": cid}
                )
            ).first()
            st_now = (
                st_row[0] if isinstance(st_row[0], dict) else json.loads(st_row[0] or "{}")
            ) if st_row else {}
        except Exception:
            st_now = {}
        if str((st_now or {}).get("step") or "") == "root_diagram":
            rows = [r for r in rows if not (r["parent_id"] or "")]
        offers = (
            await session.execute(
                text(
                    "SELECT node_id, company, city, price_rub, lead_days, terms FROM chain_offer "
                    "WHERE chat_id = :cid ORDER BY price_rub"
                ),
                {"cid": cid},
            )
        ).mappings().all()
        state_row = (
            await session.execute(text("SELECT state FROM chain_state WHERE chat_id = :cid"), {"cid": cid})
        ).first()

    state = {}
    if state_row:
        try:
            state = state_row[0] if isinstance(state_row[0], dict) else json.loads(state_row[0] or "{}")
        except Exception:
            state = {}
    result = ((state.get("optimization") or {}).get("result") or {}) if isinstance(state, dict) else {}

    by_node: Dict[str, List[Dict]] = {}
    for offer in offers:
        by_node.setdefault(offer["node_id"], []).append(dict(offer))

    nodes: Dict[str, Dict] = {}
    for row in rows:
        route = row["route"]
        if not isinstance(route, list):
            try:
                route = json.loads(route or "[]")
            except Exception:
                route = []
        raw_state = row["state"] or "open"
        nodes[row["id"]] = {
            "id": row["id"],
            "state_raw": raw_state,
            "parent": row["parent_id"] or "",
            "item": row["item"],
            "qty": row["qty"] or 1,
            "unit": row["unit"] or "шт",
            "kind": row["kind"] or "part",
            "state": raw_state,
            "route": route if isinstance(route, list) else [],
            "ord": row["ord"] or 0,
            "collapsed": bool(row["collapsed"]),
            "verified": bool(row.get("verified")) if hasattr(row, "get") else bool(row["verified"]),
            "weight_kg": row.get("weight_kg") if hasattr(row, "get") else row["weight_kg"],
            "offers": by_node.get(row["id"], []),
            "children": [],
        }
    for node in nodes.values():
        if node["children"] and node["state_raw"] != "buy":
            node["state"] = "make"
    roots = []
    for node in nodes.values():
        parent = nodes.get(node["parent"])
        if parent is None:
            roots.append(node)
        else:
            parent["children"].append(node)
    for node in nodes.values():
        node["children"].sort(key=lambda c: (c["ord"], c["item"]))
    roots.sort(key=lambda c: (c["ord"], c["item"]))

    def assign_path(node, prefix=""):
        node["path"] = prefix + node["item"]
        for child in node["children"]:
            assign_path(child, node["path"] + " / ")

    for root in roots:
        assign_path(root)

    def best_offer(node):
        priced = [o for o in node["offers"] if o.get("price_rub") not in (None, "")]
        if not priced:
            return node["offers"][0] if node["offers"] else None
        return min(priced, key=lambda o: float(o["price_rub"]))

    econ_map = dict((result.get("by_node") or {})) if isinstance(result, dict) else {}
    if not econ_map:
        def _num(value):
            if value is None or value == "":
                return None
            if isinstance(value, (int, float)):
                return float(value)
            match = re.search(r"(\d+(?:[.,]\d+)?)", str(value).replace(" ", " "))
            return float(match.group(1).replace(",", ".")) if match else None

        for node in nodes.values():
            offer = best_offer(node)
            buy = None
            lead = None
            if offer:
                raw = _num(offer.get("price_rub"))
                if raw is not None:
                    if str(offer.get("price_unit") or "unit").strip().lower() == "kg":
                        weight = _num(node.get("weight_kg"))
                        buy = round(raw * weight, 2) if weight else None
                    else:
                        buy = raw
                lead = _num(offer.get("lead_days"))
            ops_cost, ops_days, ops_ok = 0.0, 0, True
            for op in node["route"] or []:
                c = _num(op.get("cost_rub"))
                d = _num(op.get("time_days"))
                if c is None:
                    ops_ok = False
                else:
                    ops_cost += c
                ops_days += d or 0
            if node["state"] == "gap":
                buy, lead = None, None
            econ_map[node["id"]] = {
                "item": node["item"],
                "qty": float(node["qty"] or 1),
                "state": node["state"],
                "unit_buy": buy,
                "unit_make": None,
                "unit_cost": None,
                "days": None,
                "children": [c["id"] for c in node["children"]],
                "has_route": bool(node["route"]),
                "ops_cost": round(ops_cost, 2) if (node["route"] and ops_ok) else (0.0 if node["children"] else None),
                "ops_days": ops_days if node["route"] else 0,
                "lead_days": lead,
            }

    make_cost = 0.0
    make_known = True

    def card(node) -> str:
        nonlocal make_cost, make_known
        state_name = node["state"]
        badges = {
            "buy": ("b-buy", "куплено"),
            "make": ("b-make", "производим"),
            "gap": ("b-gap", "пробел: купить негде"),
            "open": ("b-open", "не раскрыто"),
        }
        if node["children"] and state_name in ("open", "make"):
            only_materials = all(c["kind"] == "material" for c in node["children"])
            cls = "b-make"
            base = f"входы: {len(node['children'])}" if only_materials else f"разбито на {len(node['children'])}"
            # у сборки со своим маршрутом видно и то, что она производится
            label = ("производим · " + base) if node["route"] else base
        elif state_name == "make" and not node["route"]:
            # «производим» без единой операции — неправда: узла ещё нет в производстве
            cls, label = "b-open", "производство без маршрута"
        else:
            cls, label = badges.get(state_name, ("b-open", state_name))
        toggle = (
            '<button class="tw" type="button" title="Свернуть ветку" aria-label="Свернуть ветку">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.5" aria-hidden="true">'
            '<path stroke-linecap="round" stroke-linejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5"></path>'
            "</svg></button>"
            if node["children"]
            else ""
        )
        econ = econ_map.get(node["id"]) or {}
        # купленный узел остаётся «покупным», даже если цену посчитать нельзя (цена за кг без массы)
        buy_ok = econ.get("unit_buy") is not None or node["state"] == "buy"
        make_ok = bool(node["children"]) or econ.get("unit_make") is not None
        active_mode = "buy" if node["state"] == "buy" else "make"
        seg = (
            f'<span class="seg" data-seg="{_esc(node["id"])}">'
            f'<button type="button" data-mode="buy"'
            + (' class="on"' if active_mode == "buy" else "")
            + ("" if buy_ok else " disabled")
            + f' title="{"купить как есть" if buy_ok else "предложения нет"}">Купить</button>'
            f'<button type="button" data-mode="make"'
            + (' class="on"' if active_mode == "make" else "")
            + ("" if make_ok else " disabled")
            + f' title="{"собрать из состава" if node["children"] else ("свой маршрут" if make_ok else "маршрута нет")}">Произвести</button>'
            "</span>"
        )
        parts = [
            f'<div class="top" data-card="{_esc(node["id"])}">',
            toggle,
            f'<span class="name">{_esc(node["item"])}</span>',
            f'<span class="qty">×{float(node["qty"] or 1):g} {_esc(node["unit"])}</span>',
            f'<span class="badge {cls}" data-badge="{_esc(node["id"])}">{label}</span>',
            (
                '<span class="badge b-gap">маршрут не проверен</span>'
                if node["state"] == "make"
                and not node.get("verified")
                and (node["route"] or node["children"])
                else ""
            ),
            seg,
            f'<span class="cmp-chip" data-cmp="{_esc(node["id"])}" style="display:none" title="разница покупки и производства"></span>',
            f'<span class="money" data-price="{_esc(node["id"])}">—</span>',
            "</div>",
        ]
        detail = []
        if node["state"] == "buy":
            offer = best_offer(node)
            if offer:
                line = f'<b>{_esc(offer.get("company"))}</b>'
                if offer.get("city"):
                    line += f' · {_esc(offer.get("city"))}'
                line += f' · {_money(offer.get("price_rub"))} · {_days(offer.get("lead_days"))}'
                if offer.get("terms"):
                    line += f' · {_esc(offer.get("terms"))}'
                if len(node["offers"]) > 1:
                    line += f' · предложений: {len(node["offers"])}'
                detail.append(line)
            else:
                detail.append("предложения нет — это пробел")
        elif node["state"] == "make":
            ops = node["route"] or []
            cost = 0.0
            known = bool(ops)
            for op in ops:
                value = op.get("cost_rub")
                try:
                    cost += float(value)
                except (TypeError, ValueError):
                    known = False
            if known:
                make_cost += cost * float(node["qty"] or 1)
            else:
                make_known = False
            if node["children"] and not ops:
                detail.append(
                    f'сборка из <b>{len(node["children"])}</b> входов · своего маршрута нет'
                )
            else:
                detail.append(f'операций в маршруте: <b>{len(ops)}</b>')
            if ops:
                detail.append(" → ".join(_esc(op.get("name") or "операция") for op in ops[:8]))
        elif node["state"] == "gap":
            detail.append("покупать негде: ни одного предложения")
        if node["collapsed"]:
            detail.append('<span class="coll">ветка свёрнута</span>')
        if detail:
            parts.append('<div class="detail">' + "<br>".join(detail) + "</div>")

        kids = "" if node["collapsed"] else "".join(
            f"<li>{card(child)}</li>" for child in node["children"]
        )
        attrs = f' data-path="{_esc(node["path"])}" data-id="{_esc(node["id"])}" title="Раскрыть этот узел"'
        return '<div class="card"' + attrs + ">" + "".join(parts) + "</div>" + (
            f'<ul class="tree">{kids}</ul>' if kids else ""
        )

    body = ""
    for root in roots:
        body += f'<ul class="tree root"><li>{card(root)}</li></ul>'

    root_item = roots[0]["item"] if roots else "изделие"
    root_qty = roots[0]["qty"] if roots else 1
    cost = result.get("cost_rub") if isinstance(result, dict) else None
    total_days = result.get("days") if isinstance(result, dict) else None
    chips = [
        f'<span class="chip">изделие: <b>{_esc(root_item)} ×{float(root_qty or 1):g}</b></span>',
        f'<span class="chip">стоимость: <b id="chip-cost">{_money(cost)}</b></span>',
        f'<span class="chip">срок: <b id="chip-days">{_days(total_days)}</b></span>',
        f'<span class="chip">узлов: <b>{len(nodes)}</b></span>',
    ]
    if isinstance(result, dict) and result.get("gaps"):
        chips.append(f'<span class="chip">пробелов: <b>{result.get("gaps")}</b></span>')
    if isinstance(result, dict) and result.get("cheaper_to_buy"):
        chips.append(f'<span class="chip">дешевле купить в узлах: <b>{result.get("cheaper_to_buy")}</b></span>')
    if not result:
        chips.append('<span class="chip">расчёт не выполнен: вызови chain_calc</span>')

    mode_text = "Участник цепочки" if mode == "participant" else "Сторонний заказчик"
    legend = (
        '<div class="legend">'
        '<span><i class="dot" style="background:var(--buy)"></i>куплено</span>'
        '<span><i class="dot" style="background:var(--make)"></i>производим</span>'
        '<span><i class="dot" style="background:var(--gap)"></i>пробел</span>'
        '<span><i class="dot" style="background:var(--open)"></i>не раскрыто</span>'
        f'<span>режим: {mode_text}</span></div>'
    )
    # отметка «схема показана» — по ней chain_next понимает, что визуализация была
    try:
        async with get_async_db() as session:
            row = (
                await session.execute(text("SELECT state FROM chain_state WHERE chat_id = :cid"), {"cid": cid})
            ).first()
            if row:
                raw = row[0] if isinstance(row[0], dict) else json.loads(row[0] or "{}")
                raw.setdefault("ui", {})["last_diagram_at"] = int(time.time())
                await session.execute(
                    text("UPDATE chain_state SET state = :state WHERE chat_id = :cid"),
                    {"cid": cid, "state": json.dumps(raw, ensure_ascii=False)},
                )
                await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("не удалось отметить показ схемы: %s", exc)

    page = (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Кооперационная цепочка</title><style>"
        + TREE_CSS
        + "</style></head><body><div class=\"wrap\">"
        + f"<h1>Кооперационная цепочка · {_esc(root_item)}</h1>"
        + '<div class="sub">Дерево изделия: что покупаем, что производим, где пробелы. Итоги — из последнего расчёта.</div>'
        + '<div class="chips">' + "".join(chips) + "</div>"
        + legend
        + body
        + '<div class="foot">'
        + '<button class="btn" id="recalc">Пересчитать</button>'
        + '<button class="btn" id="expand-all">Раскрыть пробелы</button>'
        + '<span class="hint">клик по узлу — раскрыть его в чате</span>'
        + "</div>"
        + "<script>var ECON=" + _script_json(econ_map) + ";"
        + "var MODE={},BASE={},PARENT={};"
        + "Object.keys(ECON).forEach(function(id){MODE[id]=(ECON[id].state==='buy')?'buy':'make';BASE[id]=MODE[id];"
        + "(ECON[id].children||[]).forEach(function(c){PARENT[c]=id;});});"
        + "function unit(id,force){var n=ECON[id];if(!n)return null;"
        + "var mode=force||MODE[id];"
        + "if(mode==='buy'){return (n.unit_buy===undefined)?null:n.unit_buy;}"
        + "var kids=n.children||[],own=n.ops_cost;"
        + "if(kids.length){var sum=(own===null||own===undefined)?0:own;"
        + "for(var i=0;i<kids.length;i++){var cu=unit(kids[i]);if(cu===null)return null;sum+=cu*((ECON[kids[i]].qty)||1);}return sum;}"
        + "return (own===null||own===undefined)?null:own;}"
        + "function span(id){var d=ECON[id]||{},kids=d.children||[];"
        + "if(MODE[id]==='buy'){return (d.lead_days===null||d.lead_days===undefined)?null:Number(d.lead_days);}"
        + "if(kids.length){var mx=0;for(var i=0;i<kids.length;i++){var v=span(kids[i]);if(v===null)return null;if(v>mx)mx=v;}"
        + "return mx+(d.ops_days||0);}"
        + "return (d.ops_days===null||d.ops_days===undefined)?null:Number(d.ops_days);}"
        + "function cmpText(id){var b=unit(id,'buy'),m=unit(id,'make');"
        + "if(b===null||m===null)return null;var d=b-m;"
        + "if(Math.abs(d)<0.5)return {txt:'цены равны',cls:''};"
        + "var cheaper=d<0?'buy':'make';var pct=Math.round(Math.abs(d)/Math.max(b,m)*100);"
        + "return {txt:(cheaper==='buy'?'купить':'произвести')"
        + "+' −'+Math.abs(Math.round(d)).toLocaleString('ru-RU')+' ₽ · '+pct+'%',cls:cheaper};}"
        + "function fmt(v){if(v===null||v===undefined)return '—';return Math.round(v).toLocaleString('ru-RU')+' ₽';}"
        + "function inBuy(id){var p=PARENT[id];while(p){if(MODE[p]==='buy')return true;p=PARENT[p];}return false;}"
        + "function refresh(){"
        + "Object.keys(ECON).forEach(function(id){"
        + "var el=document.querySelector('[data-price=\"'+id+'\"]');"
        + "if(el){var u=unit(id);el.innerHTML=(u===null)?'—':'<b>'+fmt(u*((ECON[id].qty)||1))+'</b>';}"
        + "var cc=document.querySelector('[data-cmp=\"'+id+'\"]');"
        + "if(cc){var r=cmpText(id);if(r){cc.textContent=r.txt;cc.className='cmp-chip '+(r.cls||'');cc.style.display='';}"
        + "else{cc.textContent='';cc.className='cmp-chip';cc.style.display='none';}}"
        + "var sg=document.querySelector('[data-seg=\"'+id+'\"]');"
        + "if(sg){Array.prototype.forEach.call(sg.children,function(b){b.classList.toggle('on',b.getAttribute('data-mode')===MODE[id]);});}"
        + "var cd=document.querySelector('[data-card=\"'+id+'\"]');"
        + "if(cd){var li=cd.closest('li');if(li)li.classList.toggle('inside',inBuy(id));cd.classList.toggle('preview',MODE[id]!==BASE[id]);}"
        + "var bd=document.querySelector('[data-badge=\"'+id+'\"]');"
        + "if(bd)bd.classList.toggle('preview',MODE[id]!==BASE[id]);"
        + "});"
        + "var total=0,ok=true,dd=0,dok=true;"
        + "Object.keys(ECON).forEach(function(id){if(PARENT[id])return;"
        + "var u=unit(id);if(u===null){ok=false;}else{total+=u*((ECON[id].qty)||1);}"
        + "var d=span(id);if(d===null){dok=false;}else if(d>dd){dd=d;}});"
        + "var c1=document.getElementById('chip-cost');if(c1)c1.textContent=ok?fmt(total):'—';"
        + "var c2=document.getElementById('chip-days');if(c2)c2.textContent=dok?('~'+Math.round(dd)+' дн'):'—';}"
        + "refresh();"
        + "function send(t){try{window.parent.postMessage({type:'input:prompt:submit',text:t},'*');}catch(e){}}"
        + "document.addEventListener('click',function(e){"
        + "var sb=e.target.closest('.seg button');"
        + "if(sb&&!sb.disabled){e.stopPropagation();e.preventDefault();"
        + "var sid=sb.closest('[data-seg]').getAttribute('data-seg');"
        + "MODE[sid]=sb.getAttribute('data-mode');refresh();return;}"
        + "var tw=e.target.closest('.tw');"
        + "if(tw){e.stopPropagation();var li=tw.closest('li');if(li){li.classList.toggle('collapsed');__fit();}return;}"
        + "var b=e.target.closest('button');"
        + "if(b&&b.id==='recalc'){send('Пересчитай цепочку через chain_calc с сохранением и покажи схему заново.');return;}"
        + "if(b&&b.id==='expand-all'){send('Найди в дереве все узлы в состоянии пробел (gap) и предложи, как их закрыть: предложение или раскрытие в производство.');return;}"
        + "var c=e.target.closest('[data-path]');"
        + "if(c){send('Раскрой узел «'+c.getAttribute('data-path')+'»: найди предложения, построй маршрут с основаниями, подбери кандидатов по операциям, затем chain_calc и покажи обновлённую схему.');}"
        + "});"
        + "</script>"
        + "<script>"
        + "function __fit(){var h=Math.ceil(document.body.getBoundingClientRect().height+10);"
        + "if(!h)return;try{parent.postMessage({type:'iframe:height',height:h},'*');}catch(e){}}"
        + "window.addEventListener('load',__fit);"
        + "[0,120,400,900,1600,2600].forEach(function(t){setTimeout(__fit,t);});"
        + "try{new ResizeObserver(__fit).observe(document.body);}catch(e){}"
        + "window.addEventListener('resize',__fit);"
        + "</script>"
        + "</div></body></html>"
    )
    return page

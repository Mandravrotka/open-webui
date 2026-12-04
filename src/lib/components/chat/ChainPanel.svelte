<!--
  PROTOTYPE — панель цепочки.
  Данные — read-API GET /api/v1/chats/{id}/chain; без чата показывается фикстура
  для отладки вида. Тема берётся из Open WebUI (dark: классы), своего
  переключателя темы нет. Строки временно без i18n: в финале — ключи.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { getChatChain } from '$lib/apis/chain';
	import ChainGraph from './ChainGraph.svelte';

	type View = 'net' | 'tree' | 'sum' | 'offers';
	type NetMode = 'graph' | 'list';
	type LimitKind = 'none' | 'days' | 'price';

	export let chatId: string | null = null;

	let view: View = 'net';
	let netMode: NetMode = 'list';
	let selectedEnt: string | null = null;
	let graphExpanded = false;

	let live: any = null;
	let loading = false;
	let loadError: string | null = null;
	let lastLoaded: string | null = null;
	let controller: AbortController | null = null;

	let limitKind: LimitKind = 'none';
	let limitDays = 15;
	let limitPrice = 24000;

	// Фикстура в форме read-API: state + counts + nodes + offers + candidates + transitions.
	// Проекции под ограничение здесь — то, что в финале посчитает сервер и вернёт
	// в state.optimization.projections; вид только выбирает готовую проекцию.
	const demoSnapshot = {
		chat_id: 'prototype',
		stamp: '2 мин назад',
		data_changed_at: 0,
		mode: 'customer',
		state: {
			optimization: {
				param: 'price',
				result: {
					cost_rub: 25100,
					days: 19,
					gaps: 2,
					incomplete: 2,
					partial: true,
					feasible: true,
					computed_at: 0,
					critical_path: ['Термоэлемент / Сопло / Круг стальной'],
					comparisons: [],
					by_node: {},
					transitions: []
				}
			}
		},
		projections: {
			base: { cost_rub: 25100, days: 19, feasible: true, changed: [] },
			by_days: [
				{
					max_days: 18,
					cost_rub: 25696,
					days: 15,
					feasible: true,
					changed: [
						{
							node: 'Сопло',
							from: 'Полимер-Литьё',
							to: 'СтанкоДеталь',
							price_delta: 596,
							days_delta: -4,
							why: 'токарная быстрее'
						}
					]
				},
				{
					max_days: 14,
					cost_rub: 26596,
					days: 13,
					feasible: true,
					changed: [
						{
							node: 'Сопло',
							from: 'Полимер-Литьё',
							to: 'СтанкоДеталь',
							price_delta: 596,
							days_delta: -4,
							why: 'токарная быстрее'
						},
						{
							node: 'Термоэлемент',
							from: 'Сварка-Про',
							to: 'Сборка-Сервис',
							price_delta: 900,
							days_delta: -2,
							why: 'сборка на месте'
						}
					]
				}
			],
			by_price: []
		},
		counts: { nodes: 14, operations: 10, enterprises: 7, gaps: 2 },
		enterprises: [
			{
				id: 'plast',
				name: 'ООО «Пласт-Форма»',
				city: 'Казань',
				layer: 'supply',
				state: 'buy',
				ops: [{ part: 'Лист АБС 2 мм', op: '4 позиции', price: '9 500 ₽', days: '2 дн' }],
				foot: 'лист 2 мм · партия от 5 кг'
			},
			{
				id: 'metall',
				name: 'ООО «Металл-Киров»',
				city: 'Киров',
				layer: 'supply',
				state: 'buy',
				ops: [{ part: 'Круг стальной 45', op: 'Сопло · термопара', price: '4 450 ₽', days: '2 дн' }],
				foot: '89 ₽/кг · отпуск от 10 кг'
			},
			{
				id: 'krepezh',
				name: 'ООО «Крепёж-Опт»',
				city: 'Москва',
				layer: 'supply',
				state: 'buy',
				ops: [{ part: 'Заклёпка 3×5,37', op: '6 шт', price: '5,40 ₽', days: '2 дн' }],
				foot: '1,10 ₽/шт · отпуск от 50 шт'
			},
			{
				id: 'polimer',
				name: 'ООО «Полимер-Литьё»',
				city: 'Киров',
				layer: 'process',
				state: 'make',
				ops: [
					{ part: 'Фланец', op: 'литьё · обрезка · чистовая', price: '1 346 ₽', days: '9 дн' },
					{ part: 'Кожух', op: 'литьё · обрезка · чистовая', price: '1 606 ₽', days: '11 дн' },
					{ part: 'Пропеллер', op: 'литьё · обрезка', price: '—', days: '—', gap: true },
					{ part: 'Крышка-гнездо', op: 'литьё · обрезка · чистовая', price: '1 800 ₽', days: '10 дн' }
				],
				foot: '4 позиции · 2 752 ₽ без пробела'
			},
			{
				id: 'stanko',
				name: 'ООО «СтанкоДеталь»',
				city: 'Киров',
				layer: 'process',
				state: 'make',
				ops: [{ part: 'Сопло', op: 'токарная · токарная · сверление', price: '1 804 ₽', days: '12 дн' }],
				foot: '1 250 ₽/ч · 1,44 ч'
			},
			{
				id: 'termo',
				name: 'АО «ТермоМаш»',
				city: 'Тула',
				layer: 'process',
				state: 'make',
				ops: [{ part: 'Термопара', op: 'термообработка', price: '1 400 ₽', days: '6 дн' }],
				foot: 'закалка + отпуск · партия 20 кг'
			},
			{
				id: 'svarka',
				name: 'ООО «Сварка-Про»',
				city: 'Киров',
				layer: 'assembly',
				state: 'make',
				ops: [{ part: 'Термоэлемент', op: 'сборка 7 позиций', price: '3 200 ₽', days: '5 дн' }],
				foot: 'сборка · сварка · контроль'
			}
		],
		transitions: [
			{
				from: 'Казань',
				to: 'Киров',
				km: '400 км',
				price: '9 500 ₽',
				days: '2 дн',
				carrier: 'ООО «Волга-Транс»',
				state: 'ok'
			},
			{
				from: 'Москва',
				to: 'Киров',
				km: '1 200 км',
				price: '18 000 ₽',
				days: '3 дн',
				carrier: 'ООО «ТрансЛайн»',
				state: 'ok'
			},
			{
				from: 'Тула',
				to: 'Киров',
				km: '1 000 км',
				price: '—',
				days: '—',
				carrier: 'перевозчик не найден',
				state: 'gap'
			}
		],
		nodes: [
			{ d: 0, item: 'Термоэлемент', qty: '×1', state: 'make', price: '—', days: '19', kids: true },
			{ d: 1, item: 'Фланец', qty: '×1', state: 'make', price: '1 346 ₽', days: '9', kids: true },
			{
				d: 2,
				item: 'Лист АБС',
				qty: '×1',
				state: 'buy',
				price: '26 ₽',
				days: '6',
				note: 'Полимер-Снаб · Киров'
			},
			{
				d: 1,
				item: 'Кожух',
				qty: '×1',
				state: 'make',
				price: '1 606 ₽',
				days: '11',
				kids: true,
				cmp: 'купить 380 ₽'
			},
			{
				d: 2,
				item: 'Лист АБС',
				qty: '×1',
				state: 'buy',
				price: '26 ₽',
				days: '6',
				note: 'Полимер-Снаб · Киров'
			},
			{ d: 1, item: 'Пропеллер', qty: '×1', state: 'gap', price: '—', days: '—', kids: true },
			{
				d: 2,
				item: 'Лист АБС',
				qty: '×1',
				state: 'gap',
				price: '—',
				days: '—',
				note: 'нет предложения — пробел'
			},
			{
				d: 1,
				item: 'Крышка-гнездо',
				qty: '×1',
				state: 'make',
				price: '1 800 ₽',
				days: '10',
				kids: true
			},
			{
				d: 2,
				item: 'Лист АБС',
				qty: '×1',
				state: 'buy',
				price: '26 ₽',
				days: '6',
				note: 'Полимер-Снаб · Киров'
			},
			{ d: 1, item: 'Сопло', qty: '×1', state: 'make', price: '1 804 ₽', days: '12', kids: true },
			{
				d: 2,
				item: 'Круг стальной',
				qty: '×1',
				state: 'buy',
				price: '4,45 ₽',
				days: '2',
				note: 'Металл-Киров · Киров'
			},
			{ d: 1, item: 'Термопара', qty: '×1', state: 'make', price: '1 400 ₽', days: '6', kids: true },
			{
				d: 2,
				item: 'Стальной пруток',
				qty: '×1',
				state: 'buy',
				price: '4,45 ₽',
				days: '2',
				note: 'Металл-Киров · Киров'
			},
			{
				d: 1,
				item: 'Заклёпка ГОСТ 12641-80',
				qty: '×6',
				state: 'buy',
				price: '5,40 ₽',
				days: '2',
				note: 'Крепёж-Опт · Москва'
			}
		],
		offers: [
			{
				node: 'Фланец',
				company: 'ООО «Полимер-Литьё»',
				city: 'Киров',
				price: '1 346 ₽',
				days: '9 дн',
				basis: 'карточка: литьё АБС, партия 50 шт',
				sel: true
			},
			{
				node: 'Кожух',
				company: 'ООО «Полимер-Литьё»',
				city: 'Киров',
				price: '380 ₽',
				days: '10 дн',
				basis: 'готовое изделие по спецификации',
				sel: false
			},
			{
				node: 'Заклёпка',
				company: 'ООО «Крепёж-Опт»',
				city: 'Москва',
				price: '1,10 ₽/шт',
				days: '2 дн',
				basis: 'прайс: заклёпка 3×5,37',
				sel: true
			}
		],
		candidates: [
			{
				op: 'Токарная черновая',
				node: 'Сопло',
				company: 'ООО «СтанкоДеталь»',
				city: 'Киров',
				price: '1 250 ₽/ч × 0,8 ч',
				days: '2 дн',
				basis: 'ставка участка',
				sel: true,
				limits: 'Ø до 380 мм — ок'
			},
			{
				op: 'Токарная чистовая',
				node: 'Сопло',
				company: 'ИП Кузьминых «Токарка-43»',
				city: 'Киров',
				price: '1 100 ₽/ч × 0,6 ч',
				days: '1 дн',
				basis: 'прайс по участкам',
				sel: false,
				limits: 'точность IT8 — ок'
			},
			{
				op: 'Термообработка',
				node: 'Термопара',
				company: 'АО «ТермоМаш»',
				city: 'Тула',
				price: '350 ₽/кг × 4 кг',
				days: '6 дн',
				basis: 'карточка: закалка от 350 ₽/кг',
				sel: true,
				limits: 'партия 20 кг — ок'
			},
			{
				op: 'Литьё',
				node: 'Пропеллер',
				company: '—',
				city: '—',
				price: '—',
				days: '—',
				basis: 'предложений нет',
				sel: false,
				limits: 'пробел'
			}
		],
		bars: [
			{ name: 'Пласт-Форма', value: '9 500 ₽', pct: 100, color: 'bg-blue-500' },
			{ name: 'Полимер-Литьё', value: '4 752 ₽', pct: 50, color: 'bg-violet-500' },
			{ name: 'Металл-Киров', value: '4 450 ₽', pct: 47, color: 'bg-blue-500' },
			{ name: 'Сварка-Про', value: '3 200 ₽', pct: 34, color: 'bg-violet-500' },
			{ name: 'СтанкоДеталь', value: '1 804 ₽', pct: 19, color: 'bg-violet-500' },
			{ name: 'ТермоМаш', value: '1 400 ₽', pct: 15, color: 'bg-violet-500' },
			{ name: 'Крепёж-Опт', value: '5 ₽', pct: 1, color: 'bg-blue-500' }
		],
		gapList: ['Пропеллер / Лист АБС — нет предложения', 'Тула → Киров — перевозчик не найден']
	};

	const views: { id: View; label: string }[] = [
		{ id: 'net', label: 'Сеть' },
		{ id: 'tree', label: 'Состав' },
		{ id: 'sum', label: 'Сводка' },
		{ id: 'offers', label: 'Кандидаты' }
	];

	const layers = [
		{ id: 'supply', title: 'Поставки' },
		{ id: 'process', title: 'Обработка' },
		{ id: 'assembly', title: 'Сборка' }
	];

	const emptyResult = {
		cost_rub: null,
		days: null,
		gaps: 0,
		incomplete: 0,
		partial: true,
		feasible: true,
		computed_at: 0,
		critical_path: [],
		comparisons: [],
		by_node: {},
		transitions: []
	};

	function emptySnapshot(id: string | null) {
		return {
			chat_id: id || '',
			stamp: '—',
			data_changed_at: 0,
			mode: 'customer',
			state: { optimization: { result: { ...emptyResult } } },
			projections: null,
			counts: { nodes: 0, operations: 0, enterprises: 0, gaps: 0 },
			enterprises: [],
			transitions: [],
			nodes: [],
			offers: [],
			candidates: [],
			bars: [],
			gapList: []
		};
	}

	const numFmt = (v: any, digits = 2) => {
		const n = Number(v);
		if (!Number.isFinite(n)) return null;
		return n.toLocaleString('ru-RU', { maximumFractionDigits: digits });
	};
	const fmtRub = (v: any) => (v == null || !Number.isFinite(Number(v)) ? '—' : `${numFmt(v)} ₽`);
	const fmtDays = (v: any) => (v == null || !Number.isFinite(Number(v)) ? '—' : `${numFmt(v, 1)} дн`);

	const relTime = (seconds: number) => {
		if (!seconds) return '—';
		const diff = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
		if (diff < 60) return 'только что';
		if (diff < 3600) return `${Math.floor(diff / 60)} мин назад`;
		if (diff < 86400) return `${Math.floor(diff / 3600)} ч назад`;
		return new Date(seconds * 1000).toLocaleDateString('ru-RU');
	};

	const modeLabel = (m: string) =>
		m === 'state' ? 'Государство' : m === 'small' ? 'Малое производство' : 'Сторонний заказчик';

	const routeOps = (n: any): any[] => {
		if (Array.isArray(n?.route)) return n.route;
		if (n?.route && Array.isArray(n.route.operations)) return n.route.operations;
		return [];
	};

	const priceUnitSuffix = (unit: string) =>
		unit === 'kg'
			? ' ₽/кг'
			: unit === 'km'
				? ' ₽/км'
				: unit === 'trip'
					? ' ₽/рейс'
					: unit === 'hour'
						? ' ₽/ч'
						: ' ₽';

	const offerPrice = (o: any) => {
		if (o?.price_rub == null) return '—';
		return `${numFmt(o.price_rub)}${priceUnitSuffix(o?.price_unit || 'unit')}`;
	};

	function adapt(liveData: any) {
		const nodes: any[] = liveData.nodes || [];
		const result = { ...emptyResult, ...(liveData.state?.optimization?.result || {}) };
		const byNode: Record<string, any> = result.by_node || {};
		const byId = new Map(nodes.map((n: any) => [n.id, n]));
		const children = new Map<string, any[]>();
		const roots: any[] = [];
		for (const n of nodes) {
			if (n.parent_id && byId.has(n.parent_id)) {
				const list = children.get(n.parent_id) || [];
				list.push(n);
				children.set(n.parent_id, list);
			} else {
				roots.push(n);
			}
		}
		const sortNodes = (list: any[]) =>
			list.sort((a, b) => (a.ord ?? 0) - (b.ord ?? 0) || String(a.id).localeCompare(String(b.id)));
		sortNodes(roots);
		children.forEach((list) => sortNodes(list));

		const tree: any[] = [];
		const walk = (n: any, depth: number) => {
			const bn = byNode[n.id] || {};
			const unit = bn.unit_cost;
			const total = unit == null ? null : Number(unit) * Number(n.qty || 1);
			const cmpRec = (result.comparisons || []).find((c: any) => c.id === n.id);
			tree.push({
				d: depth,
				item: n.item,
				qty: `×${numFmt(n.qty || 1)}`,
				state: n.state,
				price: fmtRub(total),
				days: bn.days == null ? '—' : numFmt(bn.days, 1),
				kids: (children.get(n.id) || []).length > 0,
				note: n.note || '',
				cmp: cmpRec
					? `${cmpRec.cheaper === 'buy' ? 'купить' : 'произвести'} ${fmtRub(
							cmpRec.cheaper === 'buy' ? cmpRec.buy_rub : cmpRec.make_rub
						)}`
					: null
			});
			for (const c of children.get(n.id) || []) walk(c, depth + 1);
		};
		for (const r of roots) walk(r, 0);

		// Предприятия: выбранные операции маршрута и выбранные предложения.
		const entMap = new Map<string, any>();
		const ensureEnt = (name: string, city: string, kind: string, layer: string) => {
			if (!name || name === '—') return null;
			let e = entMap.get(name);
			if (!e) {
				e = { id: name, name, city: city || '—', layer, state: 'make', ops: [], total: 0 };
				entMap.set(name, e);
			}
			if (city) e.city = city;
			const rank: Record<string, number> = { assembly: 2, process: 1, supply: 0 };
			if ((rank[layer] ?? 0) > (rank[e.layer] ?? 0)) e.layer = layer;
			return e;
		};

		const transitions: any[] = [];
		for (const n of nodes) {
			const ops = routeOps(n);
			const nodeLayer =
				n.kind === 'product' || n.kind === 'assembly'
					? 'assembly'
					: n.kind === 'material'
						? 'supply'
						: 'process';
			for (const op of ops) {
				if (op?.type === 'transport') {
					transitions.push({
						from: op.from || '—',
						to: op.to || '—',
						km: op.km == null ? '—' : `${numFmt(op.km, 1)} км`,
						price: fmtRub(op.cost_rub),
						days: fmtDays(op.time_days),
						carrier: op.company || 'перевозчик не найден',
						state: op.cost_rub == null ? 'gap' : 'ok'
					});
					continue;
				}
				const e = ensureEnt(op.company, op.city, n.kind, nodeLayer);
				if (e) {
					e.state = 'make';
					e.ops.push({
						part: n.item,
						op: op.name || 'операция',
						price: fmtRub(op.cost_rub),
						days: fmtDays(op.time_days)
					});
					if (op.cost_rub != null) e.total += Number(op.cost_rub) * Number(n.qty || 1);
				}
			}
			if (n.state === 'buy') {
				const offerAlts = byNode[n.id]?.alternatives?.offers || [];
				const chosenAlt = offerAlts.find((o: any) => o.chosen) || offerAlts[0];
				const offer = chosenAlt || (n.offers || [])[0];
				if (offer) {
					const e = ensureEnt(offer.company, offer.city, n.kind, 'supply');
					if (e) {
						e.state = e.state === 'make' ? 'make' : 'buy';
						e.ops.push({
							part: n.item,
							op: 'поставка',
							price:
								chosenAlt?.unit_buy != null
									? fmtRub(chosenAlt.unit_buy)
									: offerPrice(offer),
							days: fmtDays(chosenAlt?.lead_days ?? offer.lead_days)
						});
						if (chosenAlt?.unit_buy != null) e.total += Number(chosenAlt.unit_buy) * Number(n.qty || 1);
					}
				}
			}
		}

		if (!transitions.length) {
			for (const t of result.transitions || []) {
				transitions.push({
					from: t.from || '—',
					to: t.to || '—',
					km: t.km == null ? '—' : `${numFmt(t.km, 1)} км`,
					price: fmtRub(t.price_rub),
					days: fmtDays(t.days),
					carrier: t.carrier || 'перевозчик не найден',
					state: t.price_rub == null ? 'gap' : 'ok'
				});
			}
		}

		const ent = [...entMap.values()].map((e) => ({
			...e,
			foot: `${e.ops.length} поз.${e.total ? ` · ${fmtRub(e.total)}` : ''}`
		}));

		const offers: any[] = [];
		for (const n of nodes) {
			const offerAlts = byNode[n.id]?.alternatives?.offers || [];
			for (const o of n.offers || []) {
				const alt = offerAlts.find((x: any) => x.company === o.company);
				offers.push({
					node: n.item,
					company: o.company,
					city: o.city || '—',
					price: alt?.unit_buy != null ? fmtRub(alt.unit_buy) : offerPrice(o),
					days: fmtDays(alt?.lead_days ?? o.lead_days),
					basis: o.basis || o.terms || '',
					sel: alt ? !!alt.chosen : o === (n.offers || [])[0]
				});
			}
		}

		const candidates: any[] = [];
		for (const n of nodes) {
			const opAlts = byNode[n.id]?.alternatives?.ops || [];
			for (const group of n.candidates || []) {
				const altGroup = opAlts.find((g: any) => g.name === group.operation);
				const list = group.candidates || [];
				for (const c of list) {
					const alt = (altGroup?.candidates || []).find(
						(x: any) => x.enterprise === c.enterprise && x.cost_rub === c.cost_rub
					);
					candidates.push({
						op: group.operation,
						node: n.item,
						company: c.enterprise || '—',
						city: c.city || '—',
						price: fmtRub(c.cost_rub),
						days: fmtDays(c.time_days),
						basis: c.basis || c.source || '',
						sel: alt ? !!alt.chosen : !!c.limits_ok,
						limits:
							c.limits_note ||
							(c.limits_ok === false ? 'не проходит по ограничениям' : 'ок')
					});
				}
			}
		}

		const maxCost = Math.max(0, ...ent.map((e) => e.total));
		const bars = ent
			.filter((e) => e.total > 0)
			.sort((a, b) => b.total - a.total)
			.map((e) => ({
				name: e.name.replace(/^(ООО|АО|ИП)\s*/, '').replace(/[«»]/g, ''),
				value: fmtRub(e.total),
				pct: maxCost ? Math.max(1, Math.round((e.total / maxCost) * 100)) : 0,
				color: e.state === 'buy' ? 'bg-blue-500' : 'bg-violet-500'
			}));

		const gapList: string[] = [];
		for (const g of liveData.state?.gaps || []) {
			gapList.push(typeof g === 'string' ? g : g.description || g.text || g.id || 'пробел');
		}
		for (const n of nodes) {
			if (n.state === 'gap') gapList.push(`${n.item} — ${n.note || 'пробел'}`);
		}

		return {
			chat_id: liveData.chat_id,
			stamp: relTime(liveData.meta?.data_changed_at),
			data_changed_at: liveData.meta?.data_changed_at || 0,
			mode: liveData.state?.mode || 'customer',
			state: liveData.state,
			projections: liveData.state?.optimization?.projections || null,
			counts: {
				nodes: nodes.length,
				operations: candidates.length,
				enterprises: ent.length,
				gaps: gapList.length
			},
			enterprises: ent,
			transitions,
			nodes: tree,
			offers,
			candidates,
			bars,
			gapList
		};
	}

	function applyProjection(p: any, kind: LimitKind, value: number | null) {
		if (!p || kind === 'none' || value == null || !Number.isFinite(value)) return null;
		const base = p.base || { cost_rub: null, days: null, feasible: true, changed: [] };
		if (kind === 'price') {
			if (base.cost_rub == null || value >= base.cost_rub) {
				return { ...base, feasible: true, nearest: false, violation: null };
			}
			return {
				...base,
				feasible: false,
				nearest: true,
				violation: `ближайшая цена ${fmtRub(base.cost_rub)} — на ${fmtRub(
					base.cost_rub - value
				)} больше предела`
			};
		}
		const all = [base, ...(p.by_days || [])].filter((e: any) => e.days != null);
		const ok = all.filter((e: any) => e.days <= value);
		if (ok.length) {
			const best = ok.reduce((a: any, b: any) =>
				(a.cost_rub ?? Infinity) <= (b.cost_rub ?? Infinity) ? a : b
			);
			return { ...best, feasible: true, nearest: false, violation: null };
		}
		const nearest = all.reduce((a: any, b: any) => (a.days <= b.days ? a : b));
		return {
			...nearest,
			feasible: false,
			nearest: true,
			violation: `ближайший срок ${fmtDays(nearest.days)} — на ${fmtDays(nearest.days - value)} больше предела`
		};
	}

	async function loadChain() {
		if (!chatId) {
			live = null;
			loadError = null;
			return;
		}
		controller?.abort();
		controller = new AbortController();
		loading = true;
		loadError = null;
		try {
			const data = await getChatChain(localStorage.token, chatId, controller.signal);
			if (data) live = data;
			else if (!live) live = { chat_id: chatId, exists: false, meta: {}, nodes: [], state: null };
		} catch (e: any) {
			loadError = String(e?.message || e);
		} finally {
			loading = false;
		}
	}

	onMount(() => {
		const onFocus = () => loadChain();
		window.addEventListener('focus', onFocus);
		return () => window.removeEventListener('focus', onFocus);
	});

	$: if (chatId !== lastLoaded) {
		lastLoaded = chatId;
		live = null;
		loadChain();
	}

	$: snapshot = live
		? live.exists
			? adapt(live)
			: emptySnapshot(chatId)
		: chatId
			? loading
				? emptySnapshot(chatId)
				: loadError
					? emptySnapshot(chatId)
					: emptySnapshot(chatId)
			: demoSnapshot;

	$: ent = snapshot.enterprises;
	$: legs = snapshot.transitions;
	$: tree = snapshot.nodes;
	$: offers = snapshot.offers;
	$: candidates = snapshot.candidates;
	$: result = { ...emptyResult, ...(snapshot.state?.optimization?.result || {}) };
	$: bars = snapshot.bars || [];
	$: gapList = snapshot.gapList || [];
	$: projection = applyProjection(
		snapshot.projections,
		limitKind,
		limitKind === 'days' ? limitDays : limitKind === 'price' ? limitPrice : null
	);
	$: display = projection || {
		cost_rub: result.cost_rub,
		days: result.days,
		feasible: result.feasible !== false,
		nearest: false,
		violation: null,
		changed: []
	};
	$: changedNames = new Set((projection?.changed || []).map((c: any) => c.node));
	$: stale =
		snapshot.data_changed_at && result.computed_at && result.computed_at < snapshot.data_changed_at;

	const borderFor = (s: string) =>
		s === 'buy' ? 'border-l-blue-500' : s === 'gap' ? 'border-l-red-500' : 'border-l-violet-500';
	const dotFor = (s: string) =>
		s === 'buy' ? 'bg-blue-500' : s === 'gap' ? 'bg-red-500' : 'bg-violet-500';
	const labelFor = (s: string) => (s === 'buy' ? 'куплено' : s === 'gap' ? 'пробел' : 'производим');

	const toggleEnt = (id: string) => {
		selectedEnt = selectedEnt === id ? null : id;
	};

	const setLimit = (kind: LimitKind) => {
		limitKind = kind;
	};
</script>

<div class="flex h-full min-h-0 flex-col text-gray-700 dark:text-gray-300">
	<!-- Шапка: режим, свежесть, итоги. Отдельного переключателя темы нет. -->
	<div class="shrink-0 px-3 pb-1 pt-2">
		<div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-[14px] text-gray-500 dark:text-gray-400">
			<span class="rounded-full border border-gray-200 px-2 py-0.5 text-[13px] dark:border-gray-700">
				{modeLabel(snapshot.mode)}
			</span>
			<span class="inline-flex items-center gap-1">
				<span class="size-1.5 rounded-full bg-green-500"></span>расчёт {snapshot.stamp}
			</span>
			<span>{ent.length} предприятий</span>
			{#if loading}
				<span class="text-gray-400">обновление…</span>
			{/if}
		</div>

		{#if loadError}
			<div class="mt-2 rounded-lg border border-red-300 bg-red-50 px-2 py-1 text-[13px] text-red-700 dark:border-red-500/60 dark:bg-red-950/30 dark:text-red-300">
				Не удалось прочитать цепочку: {loadError}
			</div>
		{/if}

		<div class="mt-2 flex gap-1 overflow-x-auto scrollbar-hidden">
			{#each views as v (v.id)}
				<button
					class="whitespace-nowrap rounded-lg px-2 py-0.5 text-xs transition {view === v.id
						? 'bg-gray-100/60 font-medium text-gray-700 dark:bg-gray-800/60 dark:text-gray-200'
						: 'text-gray-500 hover:bg-gray-100/40 hover:text-gray-700 dark:text-gray-400 dark:hover:bg-gray-800/40 dark:hover:text-gray-300'}"
					on:click={() => (view = v.id)}
				>
					{v.label}
				</button>
			{/each}
		</div>

		{#if snapshot.projections}
			<div class="mt-2 rounded-lg border border-gray-200 bg-gray-50 px-2 py-1.5 dark:border-gray-800 dark:bg-gray-850">
				<div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
					<span class="text-gray-500 dark:text-gray-400">Ограничение</span>
					<div class="inline-flex overflow-hidden rounded-md border border-gray-200 text-[13px] dark:border-gray-700">
						<button
							class="px-2 py-0.5 {limitKind === 'none'
								? 'bg-gray-100 font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-200'
								: 'text-gray-500 dark:text-gray-400'}"
							on:click={() => setLimit('none')}>нет</button
						>
						<button
							class="px-2 py-0.5 {limitKind === 'days'
								? 'bg-gray-100 font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-200'
								: 'text-gray-500 dark:text-gray-400'}"
							on:click={() => setLimit('days')}>срок ≤</button
						>
						<button
							class="px-2 py-0.5 {limitKind === 'price'
								? 'bg-gray-100 font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-200'
								: 'text-gray-500 dark:text-gray-400'}"
							on:click={() => setLimit('price')}>цена ≤</button
						>
					</div>
					{#if limitKind === 'days'}
						<input
							type="number"
							min="1"
							class="w-16 rounded-md border border-gray-200 bg-white px-1.5 py-0.5 text-right tabular-nums text-gray-700 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200"
							bind:value={limitDays}
						/>
						<span class="text-gray-500 dark:text-gray-400">дн</span>
					{:else if limitKind === 'price'}
						<input
							type="number"
							min="0"
							step="100"
							class="w-24 rounded-md border border-gray-200 bg-white px-1.5 py-0.5 text-right tabular-nums text-gray-700 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200"
							bind:value={limitPrice}
						/>
						<span class="text-gray-500 dark:text-gray-400">₽</span>
					{/if}
				</div>
				{#if projection}
					<div class="mt-1 text-[13px] {projection.feasible ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}">
						{#if projection.feasible}
							допустимый набор: {fmtDays(projection.days)} · {fmtRub(projection.cost_rub)}
							{#if projection.changed?.length}
								· пожертвовали {fmtRub(projection.changed.reduce((s: number, c: any) => s + (c.price_delta || 0), 0))}
							{:else}
								· выбор не изменился
							{/if}
						{:else}
							допустимого набора нет — {projection.violation}
						{/if}
					</div>
				{:else}
					<div class="mt-1 text-[12.5px] text-gray-400 dark:text-gray-500">
						Без ограничения вид показывает сохранённый расчёт.
					</div>
				{/if}
			</div>
		{/if}

		{#if view === 'net'}
			<div class="mt-2 grid grid-cols-3 gap-2 rounded-lg bg-gray-50 px-2 py-1.5 text-[14px] dark:bg-gray-850">
				<div>
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Стоимость</div>
					<div class="font-semibold tabular-nums">{fmtRub(display.cost_rub)}</div>
					<div class="text-[12px] {result.partial || result.incomplete || result.gaps ? 'text-amber-600 dark:text-amber-400' : 'text-gray-400'}">
						{result.partial || result.incomplete || result.gaps ? 'неполно' : 'полный расчёт'}
					</div>
				</div>
				<div>
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Срок</div>
					<div class="font-semibold tabular-nums">{fmtDays(display.days)}</div>
				</div>
				<div>
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Пробелы</div>
					<div class="font-semibold tabular-nums text-red-600 dark:text-red-400">{result.gaps ?? gapList.length}</div>
				</div>
			</div>
		{/if}
	</div>

	<div class="min-h-0 flex-1 overflow-y-auto px-3 pb-4">
		{#if !live && chatId}
			<div class="mt-6 text-center text-[13px] text-gray-400 dark:text-gray-500">
				{#if loading}Читаем цепочку…{:else if loadError}Цепочка недоступна.{:else}Цепочка ещё не построена — начните с кнопки «Построить цепочку».{/if}
			</div>
		{:else if view === 'net'}
			<div class="mt-2 flex items-center justify-between gap-2">
				<div class="text-[13px] uppercase tracking-wide text-gray-400">Сеть производств</div>
				<div class="inline-flex overflow-hidden rounded-md border border-gray-200 text-[13px] dark:border-gray-700">
					<button
						class="px-2 py-1 {netMode === 'graph'
							? 'bg-gray-100 font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-200'
							: 'text-gray-500 dark:text-gray-400'}"
						on:click={() => (netMode = 'graph')}
					>
						Схема
					</button>
					<button
						class="px-2 py-1 {netMode === 'list'
							? 'bg-gray-100 font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-200'
							: 'text-gray-500 dark:text-gray-400'}"
						on:click={() => (netMode = 'list')}
					>
						Список
					</button>
				</div>
			</div>

			{#if netMode === 'graph'}
				<div class="mt-2 rounded-xl border border-gray-200 bg-gray-50 p-1 dark:border-gray-800 dark:bg-gray-850">
					<ChainGraph {ent} {selectedEnt} onSelect={toggleEnt} />
				</div>
				<button
					class="mt-2 w-full rounded-lg border border-gray-200 py-1 text-[13px] text-gray-500 transition hover:bg-gray-50 dark:border-gray-700 dark:text-gray-400 dark:hover:bg-gray-800"
					on:click={() => (graphExpanded = true)}
				>
					Развернуть схему
				</button>

				{#if selectedEnt}
					{@const sel = ent.find((x) => x.id === selectedEnt)}
					{#if sel}
						<div class="mt-2 rounded-xl border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
							<div class="flex items-baseline gap-2">
								<b class="text-[14.5px]">{sel.name}</b>
								<span class="text-[13px] text-gray-500 dark:text-gray-400">{sel.city}</span>
							</div>
							{#each sel.ops as op}
								<div class="mt-1 flex items-baseline justify-between gap-2 text-[13.5px]">
									<span class="min-w-0 truncate {op.gap ? 'text-red-600 dark:text-red-400' : ''}">{op.part}</span>
									<span class="shrink-0 tabular-nums text-gray-500 dark:text-gray-400">{op.price} · {op.days}</span>
								</div>
							{/each}
						</div>
					{/if}
				{:else}
					<div class="mt-2 text-[13px] text-gray-400 dark:text-gray-500">
						Нажмите на предприятие, чтобы увидеть операции.
					</div>
				{/if}
			{:else}
				{#each layers as layer (layer.id)}
					<div class="mb-1.5 mt-3 flex items-center gap-1.5 text-[13px] uppercase tracking-wide text-gray-400 first:mt-2 dark:text-gray-500">
						{layer.title}<span class="text-gray-300 dark:text-gray-600">{ent.filter((e) => e.layer === layer.id).length}</span>
					</div>
					{#each ent.filter((e) => e.layer === layer.id) as e (e.id)}
						<div class="mb-2 rounded-xl border border-l-2 border-gray-200 {borderFor(e.state)} bg-gray-50 p-2.5 dark:border-gray-800 dark:bg-gray-850">
							<div class="flex items-start gap-1.5">
								<span class="mt-1 size-1.5 shrink-0 rounded-full {dotFor(e.state)}"></span>
								<div class="min-w-0">
									<div class="truncate text-[15px] font-semibold leading-tight">{e.name}</div>
									<div class="text-[13px] text-gray-500 dark:text-gray-400">{e.city}</div>
								</div>
								<span class="ml-auto shrink-0 rounded-full border border-gray-200 px-1.5 py-0.5 text-[12px] text-gray-500 dark:border-gray-700 dark:text-gray-400">
									{labelFor(e.state)}
								</span>
							</div>
							<div class="mt-1.5 space-y-0.5">
								{#each e.ops as op}
									<div class="grid grid-cols-[1fr_auto_auto] items-baseline gap-x-2 text-[14px]">
										<div class="min-w-0">
											<div class="truncate font-medium {op.gap ? 'text-red-600 dark:text-red-400' : ''}">{op.part}</div>
											<div class="truncate text-[12.5px] text-gray-500 dark:text-gray-400">{op.op}{op.gap ? ' · пробел' : ''}</div>
										</div>
										<div class="text-right tabular-nums text-gray-700 dark:text-gray-300">{op.price}</div>
										<div class="min-w-[34px] text-right tabular-nums text-gray-500 dark:text-gray-400">{op.days}</div>
									</div>
								{/each}
							</div>
							<div class="mt-1.5 border-t border-dashed border-gray-200 pt-1 text-[12.5px] text-gray-500 dark:border-gray-700 dark:text-gray-400">
								{e.foot}
							</div>
						</div>
					{/each}
					{#if layer.id === 'supply'}
						<div class="mb-1.5 mt-3 flex items-center gap-1.5 text-[13px] uppercase tracking-wide text-gray-400 dark:text-gray-500">
							Перевозки<span class="text-gray-300 dark:text-gray-600">{legs.length}</span>
						</div>
						{#each legs as l}
							<div class="mb-1.5 rounded-lg border border-dashed px-2 py-1.5 text-[13.5px] {l.state === 'gap' ? 'border-red-400 bg-red-50/50 text-red-600 dark:border-red-500 dark:bg-red-950/20 dark:text-red-400' : 'border-gray-300 dark:border-gray-700'}">
								<div class="flex items-center gap-1">
									<b>{l.from}</b><span class="text-gray-400">→</span><b>{l.to}</b>
									<span class="ml-auto text-gray-500 dark:text-gray-400">{l.km}</span>
								</div>
								<div class="mt-0.5 flex justify-between gap-1 text-gray-500 dark:text-gray-400">
									<span class="truncate">{l.carrier}</span><span class="shrink-0">{l.price} · {l.days}</span>
								</div>
							</div>
						{/each}
					{/if}
				{/each}
				<div class="mt-1 text-[12.5px] text-gray-400 dark:text-gray-500">
					Внутри Кирова — без перевозки: перемещение входит в операцию.
				</div>
			{/if}
		{:else if view === 'tree'}
			<div class="mt-2 overflow-hidden rounded-xl border border-gray-200 dark:border-gray-800">
				<div class="flex items-center justify-between bg-gray-50 px-2 py-1.5 text-[12px] uppercase tracking-wide text-gray-400 dark:bg-gray-850 dark:text-gray-500">
					<span>Состав изделия</span><span>₽ · дн</span>
				</div>
				{#each tree as n}
					<div
						class="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2 border-t border-gray-100 py-1.5 pr-2 text-[14px] dark:border-gray-800"
						style="padding-left: {8 + n.d * 12}px"
					>
						<div class="flex items-start gap-1.5">
							<span class="mt-1 size-1.5 shrink-0 rounded-full {dotFor(n.state)}"></span>
							<div class="min-w-0">
								<div class="font-medium leading-snug {n.state === 'gap' ? 'text-red-600 dark:text-red-400' : ''}">
									{n.kids ? '▾ ' : ''}{n.item}
									{#if n.qty !== '×1'}<span class="text-gray-400"> {n.qty}</span>{/if}
									{#if changedNames.has(n.item)}
										<span class="ml-1 rounded-full border border-amber-400 px-1 py-0.5 text-[11px] text-amber-700 dark:border-amber-500 dark:text-amber-400">под ограничением</span>
									{/if}
								</div>
								<div class="text-[12.5px] text-gray-500 dark:text-gray-400">
									{#if n.note}{n.note}{/if}
									{#if n.cmp} · <span class="text-gray-400">{n.cmp}</span>{/if}
								</div>
							</div>
						</div>
						<div class="shrink-0 text-right tabular-nums">
							<div class="leading-snug">{n.price}</div>
							<div class="text-[12.5px] text-gray-500 dark:text-gray-400">{n.days} дн</div>
						</div>
					</div>
				{/each}
			</div>
			<div class="mt-1.5 flex flex-wrap gap-3 text-[12px] text-gray-400 dark:text-gray-500">
				<span class="inline-flex items-center gap-1"><span class="size-1.5 rounded-full bg-blue-500"></span>куплено</span>
				<span class="inline-flex items-center gap-1"><span class="size-1.5 rounded-full bg-violet-500"></span>производим</span>
				<span class="inline-flex items-center gap-1"><span class="size-1.5 rounded-full bg-red-500"></span>пробел</span>
			</div>
		{:else if view === 'sum'}
			<div class="mt-2 grid grid-cols-2 gap-2">
				<div class="rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Стоимость</div>
					<div class="text-[20px] font-semibold tabular-nums">{fmtRub(display.cost_rub)}</div>
					<div class="text-[12px] {result.partial || result.incomplete || result.gaps ? 'text-amber-600 dark:text-amber-400' : 'text-gray-500 dark:text-gray-400'}">
						{result.partial || result.incomplete || result.gaps
							? `неполно: ${result.incomplete || 0} узлов, ${result.gaps || 0} пробелов`
							: 'полный расчёт'}
					</div>
				</div>
				<div class="rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Срок</div>
					<div class="text-[20px] font-semibold tabular-nums">{fmtDays(display.days)}</div>
					<div class="text-[12px] text-gray-500 dark:text-gray-400">
						{projection ? 'под ограничением' : 'критический путь'}
					</div>
				</div>
			</div>

			{#if projection}
				<div class="mt-2 rounded-lg border px-2 py-1.5 {projection.feasible ? 'border-green-300 bg-green-50/60 dark:border-green-600/50 dark:bg-green-950/20' : 'border-red-300 bg-red-50/60 dark:border-red-500/50 dark:bg-red-950/20'}">
					<div class="text-[14px] font-semibold {projection.feasible ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}">
						{projection.feasible ? 'Ограничение выполнено' : 'Допустимого набора нет'}
					</div>
					{#if projection.violation}
						<div class="mt-0.5 text-[13px] text-red-700 dark:text-red-400">{projection.violation}</div>
					{/if}
					{#if projection.changed?.length}
						<div class="mt-1 text-[13px] text-gray-600 dark:text-gray-400">Чем пожертвовали:</div>
						{#each projection.changed as c}
							<div class="mt-0.5 flex items-baseline justify-between gap-2 text-[13px]">
								<span class="min-w-0 truncate">{c.node}: {c.from} → {c.to}</span>
								<span class="shrink-0 tabular-nums text-amber-700 dark:text-amber-400">
									+{fmtRub(c.price_delta)} · {fmtDays(c.days_delta)}
								</span>
							</div>
						{/each}
					{:else if projection.feasible}
						<div class="mt-0.5 text-[13px] text-gray-600 dark:text-gray-400">
							Текущий выбор уже укладывается — маршрут не менялся.
						</div>
					{/if}
				</div>
			{/if}

			<div class="mt-2 rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
				<div class="text-[14px] font-semibold">Критический путь</div>
				<div class="mt-1 text-[14px] text-gray-600 dark:text-gray-400">
					{#if result.critical_path?.length}
						{result.critical_path[0].split(' / ').join(' → ')}
					{:else}
						<span class="text-gray-400">не посчитан</span>
					{/if}
				</div>
				<div class="text-[13px] text-gray-500 dark:text-gray-400">
					{fmtDays(result.days)}{projection ? ` → ${fmtDays(display.days)} под ограничением` : ''}
				</div>
			</div>
			<div class="mt-2 rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
				<div class="text-[14px] font-semibold">По предприятиям</div>
				{#each bars as b}
					<div class="mt-1.5">
						<div class="flex items-baseline justify-between gap-2 text-[13.5px]">
							<span class="text-gray-600 dark:text-gray-400">{b.name}</span>
							<b class="font-medium text-gray-500 tabular-nums dark:text-gray-400">{b.value}</b>
						</div>
						<div class="mt-1 h-1 overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800">
							<div class="h-full rounded-full {b.color}" style="width: {b.pct}%"></div>
						</div>
					</div>
				{/each}
			</div>
			<div class="mt-2 rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
				<div class="flex items-center gap-1.5 text-[14px] font-semibold">
					Пробелы
					<span class="rounded-full border border-red-300 px-1.5 py-0.5 text-[11.5px] text-red-600 dark:border-red-500 dark:text-red-400">{result.gaps ?? gapList.length}</span>
				</div>
				{#each gapList.slice(0, 5) as g}
					<div class="mt-1 text-[13.5px] text-gray-600 dark:text-gray-400">{g}</div>
				{:else}
					<div class="mt-1 text-[13.5px] text-gray-400">Пробелов нет.</div>
				{/each}
			</div>
			<div class="mt-2 text-[12.5px] {stale ? 'text-amber-600 dark:text-amber-400' : 'text-gray-400 dark:text-gray-500'}">
				Расчёт {snapshot.stamp}{stale ? ' · данные менялись позже — обновите' : ' · данные не менялись'}
			</div>
		{:else if view === 'offers'}
			<div class="mb-1.5 mt-3 flex items-center gap-1.5 text-[13px] uppercase tracking-wide text-gray-400 first:mt-2 dark:text-gray-500">
				Предложения по узлам<span class="text-gray-300 dark:text-gray-600">{offers.length}</span>
			</div>
			{#each offers as o}
				<div class="mb-1.5 rounded-lg border-l-2 border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850 {o.sel ? 'border-l-green-500' : 'border-l-transparent'}">
					<div class="flex items-baseline gap-1.5">
						<b class="text-[14.5px]">{o.node}</b>
						<span class="ml-auto rounded-full border px-1.5 py-0.5 text-[12px] {o.sel ? 'border-green-500 text-green-600 dark:text-green-400' : 'border-gray-200 text-gray-500 dark:border-gray-700'}">
							{o.sel ? 'выбран' : 'альтернатива'}
						</span>
					</div>
					<div class="mt-0.5 text-[13.5px] text-gray-600 dark:text-gray-400">{o.company} · {o.city}</div>
					<div class="text-[14px] font-semibold tabular-nums">{o.price} · {o.days}</div>
					<div class="text-[12.5px] text-gray-500 dark:text-gray-400">{o.basis}</div>
				</div>
			{:else}
				<div class="mt-2 text-[13px] text-gray-400">Предложений нет.</div>
			{/each}
			<div class="mb-1.5 mt-3 flex items-center gap-1.5 text-[13px] uppercase tracking-wide text-gray-400 dark:text-gray-500">
				Кандидаты по операциям<span class="text-gray-300 dark:text-gray-600">{candidates.length}</span>
			</div>
			{#each candidates as c}
				<div class="mb-1.5 rounded-lg border-l-2 border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850 {c.limits === 'пробел' ? 'border-l-red-400 dark:border-l-red-500' : c.sel ? 'border-l-green-500' : 'border-l-transparent'}">
					<div class="flex items-baseline gap-1.5">
						<b class="text-[14.5px]">{c.op}</b>
						<span class="ml-auto rounded-full border px-1.5 py-0.5 text-[12px] {c.sel ? 'border-green-500 text-green-600 dark:text-green-400' : 'border-gray-200 text-gray-500 dark:border-gray-700'}">
							{c.sel ? 'выбран' : 'альтернатива'}
						</span>
					</div>
					<div class="mt-0.5 text-[13.5px] text-gray-600 dark:text-gray-400">
						{c.company}{c.city !== '—' ? ` · ${c.city}` : ''} · {c.node}
					</div>
					<div class="text-[14px] font-semibold tabular-nums">{c.price} · {c.days}</div>
					<div class="text-[12.5px] text-gray-500 dark:text-gray-400">{c.basis} · {c.limits}</div>
				</div>
			{:else}
				<div class="mt-2 text-[13px] text-gray-400">Кандидатов нет.</div>
			{/each}
		{/if}
	</div>
	{#if graphExpanded}
		<div
			class="fixed inset-0 z-[70] flex items-center justify-center bg-black/30 p-4"
			on:click={() => (graphExpanded = false)}
			on:keydown={(ev) => {
				if (ev.key === 'Escape') graphExpanded = false;
			}}
			role="presentation"
		>
			<div
				class="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-xl dark:border-gray-700 dark:bg-gray-900"
				on:click|stopPropagation
				role="presentation"
			>
				<div class="flex items-center justify-between border-b border-gray-100 px-4 py-2 dark:border-gray-800">
					<div class="text-sm font-semibold text-gray-700 dark:text-gray-200">Сеть производств</div>
					<button
						class="rounded-lg px-2 py-1 text-xs text-gray-500 transition hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-800"
						on:click={() => (graphExpanded = false)}
					>
						Свернуть
					</button>
				</div>
				<div class="flex min-h-0 flex-1 gap-4 overflow-auto p-4">
					<div class="mx-auto w-full min-w-[420px] max-w-[480px] flex-1">
						<ChainGraph {ent} {selectedEnt} onSelect={toggleEnt} />
					</div>
					<div class="w-64 shrink-0">
						{#if selectedEnt}
							{@const sel = ent.find((x) => x.id === selectedEnt)}
							{#if sel}
								<div class="rounded-xl border border-gray-200 bg-gray-50 p-3 dark:border-gray-800 dark:bg-gray-850">
									<div class="flex items-baseline gap-2">
										<b class="text-sm">{sel.name}</b>
										<span class="text-xs text-gray-500 dark:text-gray-400">{sel.city}</span>
									</div>
									{#each sel.ops as op}
										<div class="mt-2 flex items-baseline justify-between gap-2 text-xs">
											<span class="min-w-0 truncate {op.gap ? 'text-red-600 dark:text-red-400' : ''}">{op.part}</span>
											<span class="shrink-0 tabular-nums text-gray-500 dark:text-gray-400">{op.price} · {op.days}</span>
										</div>
									{/each}
									<div class="mt-2 border-t border-dashed border-gray-200 pt-2 text-[13px] text-gray-500 dark:border-gray-700 dark:text-gray-400">
										{sel.foot}
									</div>
								</div>
							{/if}
						{:else}
							<div class="text-xs text-gray-400 dark:text-gray-500">Нажмите на предприятие, чтобы увидеть операции.</div>
						{/if}
						<div class="mt-4 text-[13px] uppercase tracking-wide text-gray-400 dark:text-gray-500">Перевозки</div>
						{#each legs as l}
							<div class="mt-1.5 text-[14px] {l.state === 'gap' ? 'text-red-600 dark:text-red-400' : 'text-gray-600 dark:text-gray-400'}">
								<div class="flex items-center gap-1"><b>{l.from}</b><span class="text-gray-400">→</span><b>{l.to}</b><span class="ml-auto text-gray-500">{l.km}</span></div>
								<div class="flex justify-between gap-1 text-[13px] text-gray-500 dark:text-gray-400"><span>{l.carrier}</span><span>{l.price} · {l.days}</span></div>
							</div>
						{/each}
					</div>
				</div>
			</div>
		</div>
	{/if}
</div>

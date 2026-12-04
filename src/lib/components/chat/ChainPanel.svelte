<!--
  PROTOTYPE — панель цепочки на фикстуре.
  Не читает API и ничего не меняет. Тема берётся из Open WebUI (dark: классы),
  своего переключателя темы нет. Строки временно без i18n: в финале — ключи.
-->
<script lang="ts">
	import ChainGraph from './ChainGraph.svelte';
	type View = 'net' | 'tree' | 'sum' | 'offers';
	type NetMode = 'graph' | 'list';

	export let chatId: string | null = null;

	let view: View = 'net';
	let netMode: NetMode = 'list';
	let selectedEnt: string | null = null;
	let graphExpanded = false;

	// Фикстура в форме будущего read-API: state + counts + nodes + offers + candidates + transitions.
	// Проекция enterprises здесь собрана руками; в API её соберёт сервер из узлов, маршрутов и кандидатов.
	const snapshot = {
		chat_id: 'prototype',
		stamp: '2 мин назад',
		state: {
			mode: 'customer',
			optimization: {
				param: 'price',
				result: {
					cost_rub: 25100,
					days: 19,
					plants: 7,
					gaps: 2,
					partial: true,
					feasible: false
				}
			}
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
			{ from: 'Казань', to: 'Киров', km: '400 км', price: '9 500 ₽', days: '2 дн', carrier: 'ООО «Волга-Транс»', state: 'ok' },
			{ from: 'Москва', to: 'Киров', km: '1 200 км', price: '18 000 ₽', days: '3 дн', carrier: 'ООО «ТрансЛайн»', state: 'ok' },
			{ from: 'Тула', to: 'Киров', km: '1 000 км', price: '—', days: '—', carrier: 'перевозчик не найден', state: 'gap' }
		],
		nodes: [
			{ d: 0, item: 'Термоэлемент', qty: '×1', state: 'make', price: '—', days: '19', kids: true },
			{ d: 1, item: 'Фланец', qty: '×1', state: 'make', price: '1 346 ₽', days: '9', kids: true },
			{ d: 2, item: 'Лист АБС', qty: '×1', state: 'buy', price: '26 ₽', days: '6', note: 'Полимер-Снаб · Киров' },
			{ d: 1, item: 'Кожух', qty: '×1', state: 'make', price: '1 606 ₽', days: '11', kids: true, cmp: 'купить 380 ₽' },
			{ d: 2, item: 'Лист АБС', qty: '×1', state: 'buy', price: '26 ₽', days: '6', note: 'Полимер-Снаб · Киров' },
			{ d: 1, item: 'Пропеллер', qty: '×1', state: 'gap', price: '—', days: '—', kids: true },
			{ d: 2, item: 'Лист АБС', qty: '×1', state: 'gap', price: '—', days: '—', note: 'нет предложения — пробел' },
			{ d: 1, item: 'Крышка-гнездо', qty: '×1', state: 'make', price: '1 800 ₽', days: '10', kids: true },
			{ d: 2, item: 'Лист АБС', qty: '×1', state: 'buy', price: '26 ₽', days: '6', note: 'Полимер-Снаб · Киров' },
			{ d: 1, item: 'Сопло', qty: '×1', state: 'make', price: '1 804 ₽', days: '12', kids: true },
			{ d: 2, item: 'Круг стальной', qty: '×1', state: 'buy', price: '4,45 ₽', days: '2', note: 'Металл-Киров · Киров' },
			{ d: 1, item: 'Термопара', qty: '×1', state: 'make', price: '1 400 ₽', days: '6', kids: true },
			{ d: 2, item: 'Стальной пруток', qty: '×1', state: 'buy', price: '4,45 ₽', days: '2', note: 'Металл-Киров · Киров' },
			{ d: 1, item: 'Заклёпка ГОСТ 12641-80', qty: '×6', state: 'buy', price: '5,40 ₽', days: '2', note: 'Крепёж-Опт · Москва' }
		],
		offers: [
			{ node: 'Фланец', company: 'ООО «Полимер-Литьё»', city: 'Киров', price: '1 346 ₽', days: '9 дн', basis: 'карточка: литьё АБС, партия 50 шт', sel: true },
			{ node: 'Кожух', company: 'ООО «Полимер-Литьё»', city: 'Киров', price: '380 ₽', days: '10 дн', basis: 'готовое изделие по спецификации', sel: false },
			{ node: 'Заклёпка', company: 'ООО «Крепёж-Опт»', city: 'Москва', price: '1,10 ₽/шт', days: '2 дн', basis: 'прайс: заклёпка 3×5,37', sel: true }
		],
		candidates: [
			{ op: 'Токарная черновая', node: 'Сопло', company: 'ООО «СтанкоДеталь»', city: 'Киров', price: '1 250 ₽/ч × 0,8 ч', days: '2 дн', basis: 'ставка участка', sel: true, limits: 'Ø до 380 мм — ок' },
			{ op: 'Токарная чистовая', node: 'Сопло', company: 'ИП Кузьминых «Токарка-43»', city: 'Киров', price: '1 100 ₽/ч × 0,6 ч', days: '1 дн', basis: 'прайс по участкам', sel: false, limits: 'точность IT8 — ок' },
			{ op: 'Термообработка', node: 'Термопара', company: 'АО «ТермоМаш»', city: 'Тула', price: '350 ₽/кг × 4 кг', days: '6 дн', basis: 'карточка: закалка от 350 ₽/кг', sel: true, limits: 'партия 20 кг — ок' },
			{ op: 'Литьё', node: 'Пропеллер', company: '—', city: '—', price: '—', days: '—', basis: 'предложений нет', sel: false, limits: 'пробел' }
		]
	};

	const ent = snapshot.enterprises;
	const legs = snapshot.transitions;
	const tree = snapshot.nodes;
	const offers = snapshot.offers;
	const candidates = snapshot.candidates;
	const result = snapshot.state.optimization.result;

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


	const borderFor = (s: string) =>
		s === 'buy' ? 'border-l-blue-500' : s === 'gap' ? 'border-l-red-500' : 'border-l-violet-500';
	const dotFor = (s: string) =>
		s === 'buy' ? 'bg-blue-500' : s === 'gap' ? 'bg-red-500' : 'bg-violet-500';
	const labelFor = (s: string) => (s === 'buy' ? 'куплено' : s === 'gap' ? 'пробел' : 'производим');

	const bars = [
		{ name: 'Пласт-Форма', value: '9 500 ₽', pct: 100, color: 'bg-blue-500' },
		{ name: 'Полимер-Литьё', value: '4 752 ₽', pct: 50, color: 'bg-violet-500' },
		{ name: 'Металл-Киров', value: '4 450 ₽', pct: 47, color: 'bg-blue-500' },
		{ name: 'Сварка-Про', value: '3 200 ₽', pct: 34, color: 'bg-violet-500' },
		{ name: 'СтанкоДеталь', value: '1 804 ₽', pct: 19, color: 'bg-violet-500' },
		{ name: 'ТермоМаш', value: '1 400 ₽', pct: 15, color: 'bg-violet-500' },
		{ name: 'Крепёж-Опт', value: '5 ₽', pct: 1, color: 'bg-blue-500' }
	];

	const toggleEnt = (id: string) => {
		selectedEnt = selectedEnt === id ? null : id;
	};
</script>

<div class="flex h-full min-h-0 flex-col text-gray-700 dark:text-gray-300">
	<!-- Шапка: режим, свежесть, итоги. Отдельного переключателя темы нет. -->
	<div class="shrink-0 px-3 pb-1 pt-2">
		<div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-[14px] text-gray-500 dark:text-gray-400">
			<span class="rounded-full border border-gray-200 px-2 py-0.5 text-[13px] dark:border-gray-700">
				Сторонний заказчик
			</span>
			<span class="inline-flex items-center gap-1">
				<span class="size-1.5 rounded-full bg-green-500"></span>расчёт {snapshot.stamp}
			</span>
			<span>{result.plants} предприятий</span>
		</div>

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

		{#if view === 'net'}
			<div class="mt-2 grid grid-cols-3 gap-2 rounded-lg bg-gray-50 px-2 py-1.5 text-[14px] dark:bg-gray-850">
				<div>
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Стоимость</div>
					<div class="font-semibold tabular-nums">≈ 25 100 ₽</div>
					<div class="text-[12px] text-amber-600 dark:text-amber-400">неполно</div>
				</div>
				<div>
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Срок</div>
					<div class="font-semibold tabular-nums">≈ 19 дн</div>
				</div>
				<div>
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Пробелы</div>
					<div class="font-semibold tabular-nums text-red-600 dark:text-red-400">{result.gaps}</div>
				</div>
			</div>
		{/if}
	</div>

	<div class="min-h-0 flex-1 overflow-y-auto px-3 pb-4">
		{#if view === 'net'}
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
					<div class="text-[20px] font-semibold tabular-nums">≈ 25 100 ₽</div>
					<div class="text-[12px] text-amber-600 dark:text-amber-400">неполно: 2 пробела</div>
				</div>
				<div class="rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
					<div class="text-[12px] uppercase tracking-wide text-gray-400">Срок</div>
					<div class="text-[20px] font-semibold tabular-nums">≈ 19 дн</div>
					<div class="text-[12px] text-gray-500 dark:text-gray-400">критический путь</div>
				</div>
			</div>
			<div class="mt-2 rounded-lg border border-gray-200 bg-gray-50 p-2 dark:border-gray-800 dark:bg-gray-850">
				<div class="text-[14px] font-semibold">Критический путь</div>
				<div class="mt-1 text-[14px] text-gray-600 dark:text-gray-400">
					Круг стальной <span class="text-gray-400">→</span> Сопло <span class="text-gray-400">→</span> Термоэлемент
				</div>
				<div class="text-[13px] text-gray-500 dark:text-gray-400">2 + 12 + 5 = 19 дн</div>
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
					<span class="rounded-full border border-red-300 px-1.5 py-0.5 text-[11.5px] text-red-600 dark:border-red-500 dark:text-red-400">{result.gaps}</span>
				</div>
				<div class="mt-1 text-[13.5px] text-gray-600 dark:text-gray-400">Пропеллер / Лист АБС — нет предложения</div>
				<div class="text-[13.5px] text-red-600 dark:text-red-400">Тула → Киров — перевозчик не найден</div>
			</div>
			<div class="mt-2 text-[12.5px] text-gray-400 dark:text-gray-500">Расчёт {snapshot.stamp} · данные не менялись</div>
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
			{/each}
		{/if}
	</div>
	{#if graphExpanded}
		<div
			class="fixed inset-0 z-[70] flex items-center justify-center bg-black/30 p-4"
			on:click={() => (graphExpanded = false)}
			on:keydown={(ev) => { if (ev.key === 'Escape') graphExpanded = false; }}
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

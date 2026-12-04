<!-- Схема сети: только данные снимка, без демонстрационных связей и цифр. -->
<script lang="ts">
	export let ent: any[] = [];
	export let transitions: any[] = [];
	export let selectedEnt: string | null = null;
	export let onSelect: (id: string) => void = () => {};

	const layers = [
		{ id: 'supply', title: 'Поставки' },
		{ id: 'process', title: 'Обработка' },
		{ id: 'assembly', title: 'Сборка' }
	];

	const shortName = (name: string) =>
		String(name || '')
			.replace(/^(ООО|АО|ИП)\s*/, '')
			.replace(/[«»]/g, '');

	const stateLabel = (state: string) =>
		state === 'buy' ? 'куплено' : state === 'gap' ? 'пробел' : 'производим';
	const stateDot = (state: string) =>
		state === 'buy' ? 'bg-blue-500' : state === 'gap' ? 'bg-red-500' : 'bg-violet-500';
	const stateBorder = (state: string) =>
		state === 'buy'
			? 'border-l-blue-500'
			: state === 'gap'
				? 'border-l-red-500'
				: 'border-l-violet-500';
</script>

<div class="w-full text-gray-700 dark:text-gray-300">
	{#if !ent.length}
		<div
			class="rounded-lg border border-dashed border-gray-300 p-4 text-center text-[13px] text-gray-400 dark:border-gray-700 dark:text-gray-500"
		>
			Предприятий пока нет — схема появится после раскрытия узлов.
		</div>
	{:else}
		<div class="grid grid-cols-3 gap-2">
			{#each layers as layer (layer.id)}
				{@const items = ent.filter((e) => e.layer === layer.id)}
				<div class="min-w-0">
					<div
						class="mb-1 flex items-baseline gap-1 text-[11px] uppercase tracking-wide text-gray-400 dark:text-gray-500"
					>
						{layer.title}<span class="text-gray-300 dark:text-gray-600">{items.length}</span>
					</div>
					<div class="flex flex-col gap-1.5">
						{#each items as e (e.id)}
							<button
								type="button"
								class="w-full rounded-lg border border-l-2 bg-white px-2 py-1.5 text-left transition hover:bg-gray-50 dark:bg-gray-900 dark:hover:bg-gray-800 {stateBorder(
									e.state
								)} {selectedEnt === e.id
									? 'ring-1 ring-gray-400 dark:ring-gray-500'
									: ''}"
								on:click={() => onSelect(e.id)}
							>
								<div class="flex items-start gap-1">
									<span class="mt-1 size-1.5 shrink-0 rounded-full {stateDot(e.state)}"></span>
									<div class="min-w-0">
										<div class="truncate text-[12.5px] font-semibold leading-tight">
											{shortName(e.name)}
										</div>
										<div class="truncate text-[11px] text-gray-500 dark:text-gray-400">
											{e.city}
										</div>
									</div>
								</div>
								<div
									class="mt-1 flex items-baseline justify-between gap-1 text-[10.5px] text-gray-400 dark:text-gray-500"
								>
									<span class="truncate">{e.ops.length} поз.</span>
									<span class="shrink-0">{stateLabel(e.state)}</span>
								</div>
							</button>
						{:else}
							<div
								class="rounded-lg border border-dashed border-gray-200 px-2 py-3 text-center text-[11px] text-gray-300 dark:border-gray-800 dark:text-gray-600"
							>
								нет
							</div>
						{/each}
					</div>
				</div>
			{/each}
		</div>
	{/if}

	{#if transitions.length}
		<div class="mt-3 border-t border-gray-200 pt-2 dark:border-gray-800">
			<div
				class="flex items-baseline gap-1 text-[11px] uppercase tracking-wide text-gray-400 dark:text-gray-500"
			>
				Перевозки<span class="text-gray-300 dark:text-gray-600">{transitions.length}</span>
			</div>
			<div class="mt-1 flex flex-col gap-1">
				{#each transitions as t, i (i)}
					<div
						class="flex items-baseline gap-1.5 rounded-md border px-2 py-1 text-[11.5px] {t.state ===
						'gap'
							? 'border-red-300 bg-red-50/50 text-red-600 dark:border-red-500 dark:bg-red-950/20 dark:text-red-400'
							: 'border-gray-200 dark:border-gray-800'}"
					>
						<span class="min-w-0 truncate">{t.from} → {t.to}</span>
						<span class="ml-auto shrink-0 tabular-nums text-gray-500 dark:text-gray-400">
							{t.km} · {t.price}
						</span>
					</div>
				{/each}
			</div>
		</div>
	{/if}
</div>

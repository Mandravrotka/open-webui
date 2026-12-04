<!-- PROTOTYPE: схема сети производств. Тема — из Open WebUI. -->
<script lang="ts">
	export let ent: any[] = [];
	export let selectedEnt: string | null = null;
	export let onSelect: (id: string) => void = () => {};

	const graphPos: Record<string, [number, number, number, number]> = {
		plast: [8, 8, 120, 52],
		metall: [8, 74, 120, 52],
		krepezh: [8, 140, 120, 52],
		polimer: [200, 40, 132, 64],
		stanko: [200, 170, 132, 64],
		termo: [200, 300, 132, 64],
		svarka: [200, 420, 132, 64]
	};

	const strokeFor = (s: string) =>
		s === 'buy'
			? 'stroke-blue-400 dark:stroke-blue-500'
			: s === 'gap'
				? 'stroke-red-400 dark:stroke-red-500'
				: 'stroke-violet-300 dark:stroke-violet-500';

	const shortName = (name: string) =>
		name.replace('ООО ', '').replace('АО ', '').replace('«', '').replace('»', '');
</script>

<svg viewBox="0 0 340 520" class="w-full" role="img" aria-label="Сеть производств">
	<path class="fill-none stroke-gray-400 dark:stroke-gray-600" stroke-width="1.2" d="M128 34 C162 34 168 72 200 72" />
	<path class="fill-none stroke-gray-400 dark:stroke-gray-600" stroke-width="1.2" d="M128 100 C160 100 168 202 200 202" />
	<path class="fill-none stroke-gray-400 dark:stroke-gray-600" stroke-width="1.2" d="M128 166 C150 166 150 452 200 452" />
	<path class="fill-none stroke-gray-400 dark:stroke-gray-600" stroke-width="1.2" d="M266 104 C290 104 290 420 266 420" />
	<path class="fill-none stroke-gray-400 dark:stroke-gray-600" stroke-width="1.2" d="M266 234 C286 234 286 420 266 420" />
	<path class="fill-none stroke-red-400 dark:stroke-red-500" stroke-width="1.2" stroke-dasharray="3 2" d="M266 364 C286 364 286 420 266 420" />
	<text x="140" y="52" class="fill-gray-400 text-[11px] dark:fill-gray-500">400 км · 9 500 ₽</text>
	<text x="138" y="148" class="fill-gray-400 text-[11px] dark:fill-gray-500">1 200 км · 18 000 ₽</text>
	<text x="246" y="386" class="fill-red-500 text-[11px]">нет</text>
	<text x="246" y="396" class="fill-red-500 text-[11px]">перевозчика</text>

	{#each ent as e (e.id)}
		{@const p = graphPos[e.id]}
		{#if p}
			<g
				class="cursor-pointer"
				role="button"
				tabindex="0"
				on:click={() => onSelect(e.id)}
				on:keydown={(ev) => {
					if (ev.key === 'Enter' || ev.key === ' ') {
						ev.preventDefault();
						onSelect(e.id);
					}
				}}
			>
				<rect
					x={p[0]}
					y={p[1]}
					width={p[2]}
					height={p[3]}
					rx="9"
					class="fill-white {strokeFor(e.state)} dark:fill-gray-850"
					stroke-width={selectedEnt === e.id ? 2 : 1}
					stroke-dasharray={e.state === 'gap' ? '3 2' : undefined}
				/>
				<text x={p[0] + 8} y={p[1] + 17} class="fill-gray-700 text-[12.5px] font-semibold dark:fill-gray-200">
					{shortName(e.name)}
				</text>
				<text x={p[0] + 8} y={p[1] + 31} class="fill-gray-400 text-[11px] dark:fill-gray-500">{e.city}</text>
				<text x={p[0] + 8} y={p[1] + p[3] - 9} class="fill-gray-400 text-[11px] dark:fill-gray-500">
					{e.ops.length} {e.ops.length === 1 ? 'операция' : 'операции'}
				</text>
			</g>
		{/if}
	{/each}
</svg>

<!--
  PROTOTYPE — отдельная панель цепочки. Не подменяет «Управление»:
  у неё свои вкладки «Цепочка» и «Обзор», управление сюда не попадает.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { showChainPanel, showControls } from '$lib/stores';

	import Drawer from '../common/Drawer.svelte';
	import ResizableSidePanel from '../common/ResizableSidePanel.svelte';
	import ChainPanel from './ChainPanel.svelte';
	import Overview from './Overview.svelte';

	export let history;
	export let chatId = null;
	export let chatUser = null;
	export let showMessage: Function = () => {};

	type Tab = 'chain' | 'overview';

	let largeScreen = false;
	let activeTab: Tab = 'chain';
	let chainWidth = 380;

	$: hasMessages = history?.messages && Object.keys(history.messages).length > 0;
	$: if ($showControls && $showChainPanel) showChainPanel.set(false);

	const handleMediaQuery = (e: MediaQueryListEvent | MediaQueryList) => {
		largeScreen = e.matches;
	};

	onMount(() => {
		const mediaQuery = window.matchMedia('(min-width: 768px)');
		mediaQuery.addEventListener('change', handleMediaQuery);
		handleMediaQuery(mediaQuery);

		return () => {
			mediaQuery.removeEventListener('change', handleMediaQuery);
			if (!largeScreen) showChainPanel.set(false);
		};
	});
</script>

{#if !largeScreen}
	<Drawer
		show={$showChainPanel}
		onClose={() => showChainPanel.set(false)}
		onRequestClose={() => showChainPanel.set(false)}
		className="min-h-[100dvh] !bg-white dark:!bg-gray-850"
	>
		<div class="flex h-[100dvh] flex-col bg-white dark:bg-gray-900">
			<div class="flex items-center justify-between px-2 pb-2 pt-2 shrink-0">
				<div class="flex min-w-0 gap-1 overflow-x-auto scrollbar-hidden">
					<button
						class="whitespace-nowrap rounded-lg px-2.5 py-0.5 text-sm transition {activeTab === 'chain'
							? 'bg-gray-100/40 font-normal text-gray-700 dark:bg-gray-800/25 dark:text-gray-200'
							: 'text-gray-500 hover:bg-gray-100/30 hover:text-gray-600 dark:text-gray-400 dark:hover:bg-gray-800/20 dark:hover:text-gray-300'}"
						on:click={() => (activeTab = 'chain')}
					>
						Цепочка
					</button>
						<button
							class="whitespace-nowrap rounded-lg px-2.5 py-0.5 text-sm transition {activeTab === 'overview'
								? 'bg-gray-100/40 font-normal text-gray-700 dark:bg-gray-800/25 dark:text-gray-200'
								: 'text-gray-500 hover:bg-gray-100/30 hover:text-gray-600 dark:text-gray-400 dark:hover:bg-gray-800/20 dark:hover:text-gray-300'}"
							on:click={() => (activeTab = 'overview')}
						>
							Обзор
						</button>
				</div>
				<button
					class="rounded-lg p-1 text-gray-500 dark:text-gray-400"
					on:click={() => showChainPanel.set(false)}
					aria-label="Закрыть"
				>
					<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" class="size-4">
						<path stroke-linecap="round" stroke-linejoin="round" d="M6 18 18 6M6 6l12 12" />
					</svg>
				</button>
			</div>
			<div class="min-h-0 flex-1">
				{#if activeTab === 'overview'}
					{#if hasMessages}
						<Overview {history} {chatUser} onNodeClick={(e) => showMessage(e.node.data.message, true)} />
					{:else}
						<div class="flex h-full items-center justify-center p-6 text-center text-sm text-gray-400 dark:text-gray-500">
							Сообщений пока нет — обзор появится после первого ответа.
						</div>
					{/if}
				{:else}
					<ChainPanel {chatId} />
				{/if}
			</div>
		</div>
	</Drawer>
{:else}
	<ResizableSidePanel
		open={$showChainPanel}
		bind:width={chainWidth}
		minWidth={320}
		minSiblingWidth={360}
		storageKey="chainPanelSize"
		className="h-full z-10 bg-white dark:bg-gray-900"
	>
		<div class="flex h-full min-h-0 flex-col bg-white dark:bg-gray-900">
			<div class="flex items-center justify-between px-2 pb-2 pt-2 shrink-0">
				<div class="flex min-w-0 gap-1 overflow-x-auto scrollbar-hidden">
					<button
						class="whitespace-nowrap rounded-lg px-2.5 py-0.5 text-sm transition {activeTab === 'chain'
							? 'bg-gray-100/40 font-normal text-gray-700 dark:bg-gray-800/25 dark:text-gray-200'
							: 'text-gray-500 hover:bg-gray-100/30 hover:text-gray-600 dark:text-gray-400 dark:hover:bg-gray-800/20 dark:hover:text-gray-300'}"
						on:click={() => (activeTab = 'chain')}
					>
						Цепочка
					</button>
						<button
							class="whitespace-nowrap rounded-lg px-2.5 py-0.5 text-sm transition {activeTab === 'overview'
								? 'bg-gray-100/40 font-normal text-gray-700 dark:bg-gray-800/25 dark:text-gray-200'
								: 'text-gray-500 hover:bg-gray-100/30 hover:text-gray-600 dark:text-gray-400 dark:hover:bg-gray-800/20 dark:hover:text-gray-300'}"
							on:click={() => (activeTab = 'overview')}
						>
							Обзор
						</button>
				</div>
				<button
					class="rounded-lg p-1 text-gray-500 dark:text-gray-400"
					on:click={() => showChainPanel.set(false)}
					aria-label="Закрыть"
				>
					<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" class="size-4">
						<path stroke-linecap="round" stroke-linejoin="round" d="M6 18 18 6M6 6l12 12" />
					</svg>
				</button>
			</div>
			<div class="min-h-0 flex-1">
				{#if activeTab === 'overview'}
					{#if hasMessages}
						<Overview {history} {chatUser} onNodeClick={(e) => showMessage(e.node.data.message, true)} />
					{:else}
						<div class="flex h-full items-center justify-center p-6 text-center text-sm text-gray-400 dark:text-gray-500">
							Сообщений пока нет — обзор появится после первого ответа.
						</div>
					{/if}
				{:else}
					<ChainPanel {chatId} />
				{/if}
			</div>
		</div>
	</ResizableSidePanel>
{/if}

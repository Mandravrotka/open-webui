<script lang="ts">
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { goto } from '$app/navigation';

	import { createNewChat } from '$lib/apis/chats';
	import { refreshChatList } from '$lib/stores/chatList';
	import {
		models,
		selectedFolder,
		showChainModePicker,
		temporaryChatEnabled
	} from '$lib/stores';
	import { CHAIN_MODES, chainModeMeta, type ChainMode } from '$lib/chain/modes';

	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import XMark from './icons/XMark.svelte';

	const i18n: any = getContext('i18n');

	let creating: ChainMode['id'] | null = null;

	const createChain = async (mode: ChainMode) => {
		if (!mode.available || creating) return;

		creating = mode.id;
		try {
			const availableModels = $models.map((model) => model.id);
			const model =
				mode.model && availableModels.includes(mode.model)
					? mode.model
					: (availableModels[0] ?? mode.model);

			const created = await createNewChat(
				localStorage.token,
				{
					title: $i18n.t('New chain'),
					models: model ? [model] : [],
					params: {},
					history: { messages: {}, currentId: null },
					messages: [],
					tags: [],
					timestamp: Date.now()
				},
				null,
				null,
				chainModeMeta(mode.id)
			);

			if (!created?.id) throw new Error($i18n.t('Failed to create chat'));

			selectedFolder.set(null);
			await temporaryChatEnabled.set(false);
			await refreshChatList(localStorage.token, { refreshPinned: true });
			showChainModePicker.set(false);
			await goto(`/c/${created.id}`);
		} catch (error) {
			toast.error(error instanceof Error ? error.message : `${error}`);
		} finally {
			creating = null;
		}
	};
</script>

<Modal size="md" bind:show={$showChainModePicker}>
	<div class="px-4 pb-4 pt-3 text-gray-900 dark:text-gray-100">
		<div class="flex items-start justify-between gap-3">
			<div>
				<div class="text-sm font-medium">{$i18n.t('Create chain')}</div>
				<p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('Choose how to build the chain')}
				</p>
			</div>
			<button
				type="button"
				aria-label={$i18n.t('Close')}
				class="rounded-lg p-1 text-gray-500 transition hover:bg-gray-50 hover:text-gray-700 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-200"
				on:click={() => showChainModePicker.set(false)}
			>
				<XMark className="size-4" />
			</button>
		</div>

		<div class="mt-3 flex flex-col gap-2">
			{#each CHAIN_MODES as mode (mode.id)}
				<button
					type="button"
					disabled={!mode.available || creating !== null}
					class="flex w-full items-start gap-3 rounded-xl border border-gray-200 p-3 text-left transition dark:border-gray-800 {mode.available
						? 'hover:border-gray-300 hover:bg-gray-50 dark:hover:border-gray-700 dark:hover:bg-gray-850'
						: 'cursor-not-allowed opacity-60'} {creating === mode.id
						? 'border-gray-300 bg-gray-50 dark:border-gray-700 dark:bg-gray-850'
						: ''}"
					on:click={() => createChain(mode)}
				>
					<div class="min-w-0 flex-1">
						<div class="flex flex-wrap items-center gap-2">
							<span class="text-sm font-medium">{$i18n.t(mode.labelKey)}</span>
							{#if !mode.available}
								<span
									class="rounded-full bg-gray-100 px-2 py-0.5 text-[0.7rem] text-gray-500 dark:bg-gray-800 dark:text-gray-400"
								>
									{$i18n.t('Coming soon')}
								</span>
							{/if}
						</div>
						<p class="mt-1 text-xs leading-relaxed text-gray-500 dark:text-gray-400">
							{$i18n.t(mode.descriptionKey)}
						</p>
					</div>

					{#if creating === mode.id}
						<Spinner className="mt-0.5 size-4 shrink-0" />
					{/if}
				</button>
			{/each}
		</div>
	</div>
</Modal>

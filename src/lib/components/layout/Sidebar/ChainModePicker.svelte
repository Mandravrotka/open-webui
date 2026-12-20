<script lang="ts">
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { goto } from '$app/navigation';

	import { refreshChatList } from '$lib/stores/chatList';
	import {
		selectedFolder,
		showChainModePicker,
		temporaryChatEnabled
	} from '$lib/stores';
	import {
		createChainPreparation,
		deleteChainPreparation,
		listChainPreparations
	} from '$lib/apis/chain/preparations';
	import { CHAIN_MODES, type ChainMode } from '$lib/chain/modes';

	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import ChainPreparation from './ChainPreparation.svelte';
	import XMark from './icons/XMark.svelte';

	const i18n: any = getContext('i18n');

	let pickerOpen = false;
	let creating: ChainMode['id'] | null = null;
	let activePreparationId: string | null = null;
	let activeMode: ChainMode | null = null;
	let drafts: any[] = [];
	let draftsLoading = false;

	const modeLabel = (modeId: string) =>
		CHAIN_MODES.find((mode) => mode.id === modeId)?.labelKey || modeId;

	$: if ($showChainModePicker && !pickerOpen) {
		pickerOpen = true;
		activePreparationId = null;
		activeMode = null;
		loadDrafts();
	}
	$: if (!$showChainModePicker && pickerOpen) {
		pickerOpen = false;
		activePreparationId = null;
		activeMode = null;
	}

	const errorMessage = (error: unknown) =>
		error instanceof Error ? error.message : `${error}`;

	const loadDrafts = async () => {
		draftsLoading = true;
		try {
			drafts = await listChainPreparations(localStorage.token);
		} catch (error) {
			console.error(error);
			drafts = [];
		} finally {
			draftsLoading = false;
		}
	};

	const openMode = async (mode: ChainMode) => {
		if (!mode.available || creating) return;
		creating = mode.id;
		try {
			const draft = await createChainPreparation(localStorage.token, mode.id);
			if (!draft?.id) throw new Error('Не удалось создать черновик подготовки');
			activeMode = mode;
			activePreparationId = draft.id;
		} catch (error) {
			toast.error(errorMessage(error));
		} finally {
			creating = null;
		}
	};

	const openDraft = (draft: any) => {
		const mode = CHAIN_MODES.find((item) => item.id === draft.mode) || CHAIN_MODES[0];
		activeMode = mode;
		activePreparationId = draft.id;
	};

	const removeDraft = async (event: MouseEvent, draft: any) => {
		event.stopPropagation();
		if (!confirm('Удалить черновик подготовки?')) return;
		try {
			await deleteChainPreparation(localStorage.token, draft.id);
			drafts = drafts.filter((item) => item.id !== draft.id);
		} catch (error) {
			toast.error(errorMessage(error));
		}
	};

	const draftTitle = (draft: any) => {
		const description = String(draft?.data?.form?.description || '').trim().split('\n')[0];
		if (description) return description.length > 72 ? `${description.slice(0, 72)}…` : description;
		const sources = draft?.data?.sources || [];
		if (sources.length) return sources[0]?.name || 'Подготовка по файлу';
		return 'Подготовка без описания';
	};

	const formatTime = (timestamp: number) => {
		try {
			return new Date(timestamp * 1000).toLocaleString('ru-RU', {
				day: '2-digit',
				month: '2-digit',
				hour: '2-digit',
				minute: '2-digit'
			});
		} catch {
			return '';
		}
	};

	const handleCreated = async (event: CustomEvent<{ chatId: string }>) => {
		const chatId = event.detail?.chatId;
		if (!chatId) return;
		selectedFolder.set(null);
		await temporaryChatEnabled.set(false);
		await refreshChatList(localStorage.token, { refreshPinned: true });
		showChainModePicker.set(false);
		await goto(`/c/${chatId}`);
	};

	const backToModes = () => {
		activePreparationId = null;
		activeMode = null;
		loadDrafts();
	};
</script>

<Modal size={activePreparationId ? '2xl' : 'md'} bind:show={$showChainModePicker}>
	{#if activePreparationId && activeMode}
		<ChainPreparation
			preparationId={activePreparationId}
			mode={activeMode}
			on:back={backToModes}
			on:close={() => showChainModePicker.set(false)}
			on:created={handleCreated}
		/>
	{:else}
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
						on:click={() => openMode(mode)}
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

			{#if draftsLoading}
				<div class="mt-4 flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
					<Spinner className="size-3.5" /> Загружаем сохранённые подготовки…
				</div>
			{:else if drafts.length}
				<div class="mt-4 border-t border-gray-100 pt-3 dark:border-gray-800">
					<div class="text-xs font-medium text-gray-500 dark:text-gray-400">
						Сохранённые подготовки
					</div>
					<div class="mt-2 flex max-h-56 flex-col gap-1.5 overflow-y-auto">
						{#each drafts as draft (draft.id)}
							<div
								class="flex items-center gap-2 rounded-lg border border-gray-200 pr-2 transition hover:bg-gray-50 dark:border-gray-800 dark:hover:bg-gray-850"
							>
								<button
									type="button"
									class="min-w-0 flex-1 px-2.5 py-2 text-left"
									on:click={() => openDraft(draft)}
								>
									<div class="truncate text-xs font-medium text-gray-700 dark:text-gray-200">
										{draftTitle(draft)}
									</div>
									<div class="mt-0.5 flex flex-wrap items-center gap-1.5 text-[0.7rem] text-gray-400 dark:text-gray-500">
										<span>{$i18n.t(modeLabel(draft.mode))}</span>
										<span>·</span>
										<span>{formatTime(draft.updated_at)}</span>
									</div>
								</button>
								<button
									type="button"
									aria-label="Удалить черновик"
									class="rounded-md p-1 text-gray-400 transition hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/30"
									on:click={(event) => removeDraft(event, draft)}
								>
									<XMark className="size-3.5" />
								</button>
							</div>
						{/each}
					</div>
				</div>
			{/if}
		</div>
	{/if}
</Modal>

<script lang="ts">
	import type { TerminalContext } from '$lib/types';
	import { toast } from 'svelte-sonner';
	import { marked } from 'marked';
	import DOMPurify from 'dompurify';

	import { onMount, getContext, tick, createEventDispatcher } from 'svelte';
	import { blur, fade } from 'svelte/transition';

	const dispatch = createEventDispatcher();

	import { updateFolderById } from '$lib/apis/folders';

	import {
		config,
		user,
		models as _models,
		temporaryChatEnabled,
		selectedFolder
	} from '$lib/stores';
	import { refreshChatList, refreshFolderChatLists } from '$lib/stores/chatList';
	import { sanitizeResponseContent, extractCurlyBraceWords } from '$lib/utils';
	import {
		resolveLocalizedModelDescription,
		resolveLocalizedModelName,
		resolveLocalizedModelPromptSuggestions,
		resolveLocalizedPromptSuggestions
	} from '$lib/utils/localizedContent';
	import { WEBUI_API_BASE_URL, WEBUI_BASE_URL } from '$lib/constants';

	import Suggestions from './Suggestions.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import EyeSlash from '$lib/components/icons/EyeSlash.svelte';
	import MessageInput from './MessageInput.svelte';
	import FolderPlaceholder from './Placeholder/FolderPlaceholder.svelte';
	import FolderTitle from './Placeholder/FolderTitle.svelte';

	const i18n: any = getContext('i18n');

	export let createMessagePair: Function;
	export let stopResponse: Function;

	export let autoScroll = false;
	export let callActive = false;
	export let callEnabled = true;

	export let atSelectedModel: Model | undefined;
	export let selectedModels: [''];
	export let onModelSelect: (models: string[]) => void = () => {};

	export let history;
	export let chatId = '';

	export let prompt = '';
	export let files = [];
	export let terminalContext: TerminalContext | null = null;
	export let messageInput = null;

	export let selectedToolIds = [];
	export let selectedSkillIds = [];
	export let selectedFilterIds = [];
	export let pendingOAuthTools = [];

	export let showCommands = false;

	export let imageGenerationEnabled = false;
	export let codeInterpreterEnabled = false;
	export let webSearchEnabled = false;
	export let toolApprovalMode = 'full';
	export let onToolApprovalModeChange: Function = () => {};
	export let oauthRedirectHandler: Function = () => {};

	export let onUpload: Function = (e) => {};
	export let onUpdate: (data?: { file?: any }) => void = () => {};
	export let onSelect = (e) => {};
	export let onChange = (e) => {};
	export let onWebSearchToggle: Function = () => {};
	export let messageQueue: { id: string; prompt: string; files: any[] }[] = [];
	export let onQueueSendNow: (id: string) => void = () => {};
	export let onQueueEdit: (id: string) => void = () => {};
	export let onQueueDelete: (id: string) => void = () => {};
	export let askUser = {
		show: false,
		questions: [],
		allowOther: true,
		timeoutMs: null,
		onConfirm: (_value: any) => {},
		onCancel: () => {}
	};

	export let dragged = false;

	// 🎓 Переменные для зоны загрузки файлов
	let uploadedFiles: any[] = [];
	let fileInput: HTMLInputElement;

	function triggerUpload() {
		fileInput.click();
	}

	function handleFileSelect(e: Event) {
		const target = e.target as HTMLInputElement;
		const files = Array.from(target.files || []);
		if (files.length > 0) {
			uploadedFiles = [...uploadedFiles, ...files];
			toast.success(`Добавлено файлов: ${files.length}`);
		}
	}

	function handleAnalyze() {
		if (uploadedFiles.length === 0) return;
		toast.info("Начинается анализ технологической документации...", { duration: 3000 });
		// В Спринте 3 здесь будет вызов API бэкенда для запуска анализа
		console.log("Файлы для отправки на бэкенд:", uploadedFiles);
	}

	let models = [];
	export let selectedModelIdx = 0;
	let selectedModel;
	let selectedModelName = '';
	let selectedModelDescription = '';
	let selectedSuggestionPrompts = [];

	$: models = selectedModels.map((id) => $_models.find((m) => m.id === id));
	$: selectedModel = atSelectedModel ?? models[selectedModelIdx];
	$: selectedModelName = resolveLocalizedModelName(selectedModel, $i18n.language);
	$: selectedModelDescription =
		$config?.license_metadata?.chat_placeholder_description ||
		resolveLocalizedModelDescription(selectedModel, $i18n.language);
	$: selectedSuggestionPrompts =
		resolveLocalizedModelPromptSuggestions(atSelectedModel, $i18n.language) ??
		resolveLocalizedModelPromptSuggestions(models[selectedModelIdx], $i18n.language) ??
		resolveLocalizedPromptSuggestions(
			$config?.default_prompt_suggestions,
			$config?.default_prompt_suggestions_i18n ?? {},
			$i18n.language,
			(key) => $i18n.t(key)
		);

	// True when viewing a shared folder the current user doesn't own AND lacks write access
	$: folderReadOnly =
		$selectedFolder != null &&
		$selectedFolder.user_id !== $user?.id &&
		!$selectedFolder.write_access;
</script>

<div class="m-auto w-full max-w-[58rem] px-1 @2xl:px-20 translate-y-6 py-24 text-center">
	{#if $temporaryChatEnabled}
		<Tooltip
			content={$i18n.t("This chat won't appear in history and your messages will not be saved.")}
			className="w-full flex justify-center mb-0.5"
			placement="top"
		>
			<div class="flex items-center gap-1.5 text-gray-500 text-xs my-1 w-fit">
				<EyeSlash strokeWidth="2" className="size-3.5" />{$i18n.t('Temporary Chat')}
			</div>
		</Tooltip>
	{/if}

	<div class="w-full text-3xl text-gray-800 dark:text-gray-100 text-center flex items-center gap-4">
		<div class="w-full flex flex-col justify-center items-center">
			{#if $selectedFolder}
				<FolderTitle
					folder={$selectedFolder}
					readOnly={folderReadOnly}
					onUpdate={async () => {
						await Promise.all([refreshChatList(localStorage.token), refreshFolderChatLists(null)]);
					}}
					onDelete={async () => {
						await Promise.all([refreshChatList(localStorage.token), refreshFolderChatLists(null)]);

						selectedFolder.set(null);
					}}
				/>
			{:else}
				<div class="flex flex-col items-center justify-center w-full max-w-2xl px-4 mt-2 mb-6" in:fade={{ duration: 300 }}>
					<div class="p-5 bg-blue-600/10 dark:bg-blue-500/10 rounded-2xl mb-5 shadow-sm">
						<svg xmlns="http://www.w3.org/2000/svg" class="h-14 w-14 text-blue-600 dark:text-blue-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.5">
							<path stroke-linecap="round" stroke-linejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
						</svg>
					</div>

					<h2 class="text-3xl font-bold text-gray-800 dark:text-gray-100 mb-3 text-center leading-tight">
						Загрузите технологическую документацию
					</h2>

					<p class="text-base text-gray-500 dark:text-gray-400 text-center max-w-lg mb-6 leading-relaxed">
						Для начала построения кооперационной цепочки загрузите маршрутные или операционные карты (PDF, DOCX, XLSX или изображения).
						Интеллектуальный ассистент проанализирует требования и предложит оптимальных подрядчиков.
					</p>

					<div class="flex flex-wrap justify-center gap-3">
						<div class="px-4 py-2.5 bg-blue-50 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300 rounded-xl border border-blue-200 dark:border-blue-800 text-sm font-medium flex items-center gap-2 shadow-sm">
							<svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
								<path stroke-linecap="round" stroke-linejoin="round" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
							</svg>
							Поддержка форматов ЕСТД (ГОСТ 3.1105)
						</div>
						<div class="px-4 py-2.5 bg-emerald-50 dark:bg-emerald-900/30 text-emerald-700 dark:text-emerald-300 rounded-xl border border-emerald-200 dark:border-emerald-800 text-sm font-medium flex items-center gap-2 shadow-sm">
							<svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
								<path stroke-linecap="round" stroke-linejoin="round" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
							</svg>
							Авто-извлечение операций и допусков
						</div>
					</div>
				</div>
			{/if}

						<!-- 🎓 КАСТОМНАЯ ЗОНА ЗАГРУЗКИ ФАЙЛОВ (вместо текстового ввода) -->

            			<div class="w-full max-w-2xl mx-auto mt-6 mb-8" in:fly={{ y: 20, duration: 300 }}>
            				<div
            					class="relative border-2 border-dashed border-gray-300 dark:border-gray-600 rounded-2xl p-8 text-center cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800/50 hover:border-blue-400 dark:hover:border-blue-500 transition-all duration-200 group"
            					on:click={triggerUpload}
            					on:dragover|preventDefault
            					on:drop|preventDefault={(e) => handleFileSelect(e)}
            				>
            					<!-- Скрытый инпут для выбора файлов -->
            					<input
            						type="file"
            						multiple
            						bind:this={fileInput}
            						class="hidden"
            						accept=".pdf,.docx,.doc,.xlsx,.xls,.jpg,.jpeg,.png"
            						on:change={handleFileSelect}
            					/>

            					{#if uploadedFiles.length === 0}
            						<!-- Состояние 1: Файлы не выбраны -->
            						<div class="flex flex-col items-center gap-4">
            							<div class="p-4 bg-blue-100 dark:bg-blue-900/40 rounded-full group-hover:scale-110 transition-transform duration-200">
            								<svg xmlns="http://www.w3.org/2000/svg" class="h-8 w-8 text-blue-600 dark:text-blue-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
            									<path stroke-linecap="round" stroke-linejoin="round" d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
            								</svg>
            							</div>
            							<div>
            								<p class="text-lg font-semibold text-gray-800 dark:text-gray-100">Перетащите файлы сюда или нажмите для выбора</p>
            								<p class="text-sm text-gray-500 dark:text-gray-400 mt-1">Поддерживаются: PDF, DOCX, XLSX, JPG, PNG</p>
            							</div>
            						</div>
            					{:else}
            						<!-- Состояние 2: Файлы выбраны -->
            						<div class="flex flex-col items-center gap-5">
            							<div class="w-full space-y-2 max-h-48 overflow-y-auto pr-2 custom-scrollbar">
            								{#each uploadedFiles as file, i}
            									<div class="flex items-center gap-3 p-3 bg-gray-100 dark:bg-gray-700/50 rounded-xl text-left border border-gray-200 dark:border-gray-600">
            										<!-- Иконка файла -->
            										<svg xmlns="http://www.w3.org/2000/svg" class="h-5 w-5 text-blue-500 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
            											<path stroke-linecap="round" stroke-linejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
            										</svg>
            										<span class="font-medium text-gray-800 dark:text-gray-200 text-sm truncate flex-1">{file.name}</span>
            										<span class="text-xs text-gray-500 dark:text-gray-400 flex-shrink-0">{(file.size / 1024).toFixed(1)} KB</span>

            										<!-- Кнопка удаления файла -->
            										<button
            											on:click|stopPropagation={() => uploadedFiles = uploadedFiles.filter((_, idx) => idx !== i)}
            											class="p-1 hover:bg-red-100 dark:hover:bg-red-900/30 text-gray-400 hover:text-red-500 rounded-full transition"
            										>
            											<svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
            												<path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
            											</svg>
            										</button>
            									</div>
            								{/each}
            							</div>

            							<div class="flex gap-3 mt-2">
            								<button
            									on:click|stopPropagation={() => uploadedFiles = []}
            									class="px-4 py-2.5 text-gray-600 dark:text-gray-300 hover:bg-gray-200 dark:hover:bg-gray-700 rounded-xl transition font-medium"
            								>
            									Очистить
            								</button>
            								<button
            									on:click|stopPropagation={handleAnalyze}
            									class="px-6 py-2.5 bg-blue-600 hover:bg-blue-700 text-white rounded-xl transition font-medium shadow-lg shadow-blue-600/20 flex items-center gap-2"
            								>
            									<svg xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
            										<path stroke-linecap="round" stroke-linejoin="round" d="M13 10V3L4 14h7v7l9-11h-7z" />
            									</svg>
            									Проанализировать ТД
            								</button>
            							</div>
            						</div>
            					{/if}
            				</div>
            			</div>
            			<!-- 🎓 КОНЕЦ КАСТОМНОЙ ЗОНЫ ЗАГРУЗКИ -->
		</div>
	</div>


</div>

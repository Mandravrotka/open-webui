<script lang="ts">
	import { createEventDispatcher, getContext, onDestroy, onMount, tick } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { uploadFile } from '$lib/apis/files';
	import {
		approveChainPreparation,
		addChainPreparationSources,
		chatChainPreparation,
		deleteChainPreparationSource,
		getChainPreparation,
		planChainPreparation,
		reviewChainPreparationSources,
		updateChainPreparationForm,
		updateChainPreparationSource
	} from '$lib/apis/chain/preparations';
	import type { ChainMode } from '$lib/chain/modes';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import XMark from './icons/XMark.svelte';

	export let preparationId: string;
	export let mode: ChainMode;

	const dispatch = createEventDispatcher();
	const i18n: any = getContext('i18n');

	const inputClass =
		'w-full rounded-lg border border-gray-200/80 bg-white px-2.5 py-2 text-sm text-gray-800 outline-hidden transition-colors placeholder:text-gray-300 focus:border-blue-400 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100 dark:placeholder:text-gray-600 dark:focus:border-blue-500';
	const areaClass = `${inputClass} resize-y`;
	const radioClass =
		'rounded-lg border px-2.5 py-1.5 text-xs transition cursor-pointer select-none';

	const MODE_LABELS: Record<string, string> = {
		customer: 'Сторонний заказчик',
		state: 'Государство',
		'small-production': 'Малое производство'
	};

	let preparation: any = null;
	let data: any = null;
	let form: any = null;
	let loading = true;
	let stage: 'form' | 'discussion' = 'form';

	let saving = false;
	let uploadBusy = false;
	let reviewBusy = false;
	let sourceBusy = '';
	let chatBusy = false;
	let planBusy = false;
	let approveBusy = false;
	let showErrors = false;

	let fileInput: HTMLInputElement;
	let chatInput = '';
	let messagesEl: HTMLDivElement | null = null;
	let saveTimer: ReturnType<typeof setTimeout> | null = null;
	let initializing = true;

	type PrepOptions = { keepForm?: boolean; keepStage?: boolean };

	const defaultForm = () => ({
		goal: '',
		criterion: '',
		criterion_detail: '',
		budget_mode: '',
		budget_rub: null,
		deadline_mode: '',
		deadline_days: null,
		depth_level: 1,
		depth_notes: '',
		description: '',
		discuss: {
			goal: false,
			criterion: false,
			budget: false,
			deadline: false,
			depth: false
		}
	});

	const normalizeLocalForm = (raw: any) => {
		const base = defaultForm();
		const source = raw && typeof raw === 'object' ? raw : {};
		return {
			...base,
			...source,
			discuss: { ...base.discuss, ...(source.discuss || {}) }
		};
	};

	const applyPreparation = (res: any, options: PrepOptions = {}) => {
		if (!res) return;
		initializing = true;
		preparation = res;
		data = res.data || {};
		if (!options.keepForm) form = normalizeLocalForm(data.form);
		if (!options.keepStage && data.messages?.length) stage = 'discussion';
		tick().then(() => {
			initializing = false;
			return scrollMessages();
		});
	};

	const loadPreparation = async () => {
		loading = true;
		try {
			const res = await getChainPreparation(localStorage.token, preparationId);
			if (!res) throw new Error('Подготовка не найдена');
			applyPreparation(res);
		} catch (error) {
			toast.error(error instanceof Error ? error.message : `${error}`);
		} finally {
			loading = false;
			await tick();
			initializing = false;
		}
	};

	onMount(loadPreparation);

	onDestroy(() => {
		if (saveTimer) {
			clearTimeout(saveTimer);
			saveTimer = null;
			if (preparation?.status === 'draft' && form) saveForm(false);
		}
	});

	const formErrors = (currentForm: any, sources: any[]) => {
		const errors: string[] = [];
		const discuss = currentForm?.discuss || {};
		if (!discuss.goal && !String(currentForm?.goal || '').trim()) {
			errors.push('Укажите цель и желаемый результат или отметьте пункт «Обсудить».');
		}
		if (!discuss.criterion && !['price', 'time'].includes(currentForm?.criterion)) {
			errors.push('Выберите критерий «цена» или «срок» либо отметьте «Обсудить».');
		}
		if (!discuss.budget) {
			if (!['none', 'value'].includes(currentForm?.budget_mode)) {
				errors.push('Укажите бюджет, выберите «без ограничения» или «Обсудить».');
			} else if (
				currentForm?.budget_mode === 'value' &&
				(currentForm?.budget_rub === null ||
					currentForm?.budget_rub === undefined ||
					currentForm?.budget_rub === '')
			) {
				errors.push('Укажите числовое значение бюджета или выберите «без ограничения».');
			}
		}
		if (!discuss.deadline) {
			if (!['none', 'value'].includes(currentForm?.deadline_mode)) {
				errors.push('Укажите предельный срок, выберите «без ограничения» или «Обсудить».');
			} else if (
				currentForm?.deadline_mode === 'value' &&
				(currentForm?.deadline_days === null ||
					currentForm?.deadline_days === undefined ||
					currentForm?.deadline_days === '')
			) {
				errors.push('Укажите срок в днях или выберите «без ограничения».');
			}
		}
		if (!String(currentForm?.description || '').trim() && !(sources || []).length) {
			errors.push('Приложите хотя бы один файл или опишите задачу текстом.');
		}
		return errors;
	};

	$: validationErrors = form ? formErrors(form, data?.sources || []) : [];
	$: pendingSources = (data?.sources || []).some((source: any) => source.status === 'pending');
	$: failedSources = (data?.sources || []).some((source: any) => source.status === 'error');
	$: unconfirmedSources = (data?.sources || []).filter((source: any) => !source.confirmed).length;
	$: reviewError = Boolean(data?.source_review?.error);
	$: plan = data?.plan || null;
	$: canApprove = Boolean(
		plan?.ready &&
			!(plan?.open_issues || []).length &&
			!pendingSources &&
			!failedSources &&
			unconfirmedSources === 0 &&
			!reviewError
	);

	const formatError = (error: unknown) => (error instanceof Error ? error.message : `${error}`);

	const scheduleSave = () => {
		if (initializing) return;
		if (saveTimer) clearTimeout(saveTimer);
		saveTimer = setTimeout(() => {
			saveForm(false);
		}, 700);
	};

	const saveForm = async (showToast = true) => {
		if (!preparation || saving) return true;
		if (saveTimer) {
			clearTimeout(saveTimer);
			saveTimer = null;
		}
		saving = true;
		try {
			const res = await updateChainPreparationForm(
				localStorage.token,
				preparation.id,
				JSON.parse(JSON.stringify(form))
			);
			preparation = res;
			data = res.data;
			if (showToast) toast.success('Черновик сохранён');
			return true;
		} catch (error) {
			toast.error(formatError(error));
			return false;
		} finally {
			saving = false;
		}
	};

	const startDiscussion = async () => {
		showErrors = true;
		if (validationErrors.length || pendingSources || reviewBusy || uploadBusy) return;
		const saved = await saveForm(false);
		if (!saved) return;
		stage = 'discussion';
		await tick();
		scrollMessages();
	};

	const backToForm = () => {
		stage = 'form';
	};

	const uploadSources = async (event: Event) => {
		const input = event.currentTarget as HTMLInputElement;
		const files = Array.from(input.files || []);
		input.value = '';
		if (!files.length || uploadBusy) return;
		uploadBusy = true;
		const fileIds: string[] = [];
		try {
			for (const file of files) {
				const uploaded = await uploadFile(localStorage.token, file, null, true);
				if (uploaded?.id) {
					fileIds.push(uploaded.id);
				} else if (uploaded?.error) {
					toast.error(String(uploaded.error));
				}
			}
			if (fileIds.length) {
				reviewBusy = true;
				const res = await addChainPreparationSources(
					localStorage.token,
					preparation.id,
					fileIds
				);
				applyPreparation(res, { keepForm: true, keepStage: true });
			}
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			uploadBusy = false;
			reviewBusy = false;
		}
	};

	const runSourceReview = async () => {
		if (reviewBusy) return;
		reviewBusy = true;
		try {
			const res = await reviewChainPreparationSources(localStorage.token, preparation.id);
			applyPreparation(res, { keepForm: true, keepStage: true });
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			reviewBusy = false;
		}
	};

	const updateSource = async (
		fileId: string,
		payload: { confirmed?: boolean; user_note?: string }
	) => {
		sourceBusy = fileId;
		try {
			const res = await updateChainPreparationSource(
				localStorage.token,
				preparation.id,
				fileId,
				payload
			);
			applyPreparation(res, { keepForm: true, keepStage: true });
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			sourceBusy = '';
		}
	};

	const removeSource = async (fileId: string) => {
		sourceBusy = fileId;
		try {
			reviewBusy = true;
			const res = await deleteChainPreparationSource(localStorage.token, preparation.id, fileId);
			applyPreparation(res, { keepForm: true, keepStage: true });
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			sourceBusy = '';
			reviewBusy = false;
		}
	};

	const scrollMessages = async () => {
		await tick();
		if (messagesEl) messagesEl.scrollTop = messagesEl.scrollHeight;
	};

	const sendChatMessage = async () => {
		const message = chatInput.trim();
		if (!message || chatBusy) return;
		chatBusy = true;
		chatInput = '';
		try {
			const res = await chatChainPreparation(localStorage.token, preparation.id, message);
			applyPreparation(res, { keepForm: true, keepStage: true });
			await scrollMessages();
		} catch (error) {
			chatInput = message;
			toast.error(formatError(error));
		} finally {
			chatBusy = false;
		}
	};

	const onChatKeydown = (event: KeyboardEvent) => {
		if (event.key === 'Enter' && !event.shiftKey) {
			event.preventDefault();
			sendChatMessage();
		}
	};

	const formPlan = async () => {
		if (planBusy) return;
		planBusy = true;
		try {
			const res = await planChainPreparation(localStorage.token, preparation.id);
			applyPreparation(res, { keepForm: true, keepStage: true });
			await tick();
			scrollMessages();
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			planBusy = false;
		}
	};

	const approvePlan = async () => {
		if (!canApprove || approveBusy) return;
		approveBusy = true;
		try {
			const res = await approveChainPreparation(localStorage.token, preparation.id);
			if (!res?.chat_id) throw new Error('Чат не создан');
			dispatch('created', { chatId: res.chat_id });
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			approveBusy = false;
		}
	};

	const statusTone = (status: string) => {
		if (status === 'ok') return 'text-green-700 bg-green-50 dark:text-green-300 dark:bg-green-950/40';
		if (status === 'warning')
			return 'text-amber-700 bg-amber-50 dark:text-amber-300 dark:bg-amber-950/40';
		if (status === 'error') return 'text-red-700 bg-red-50 dark:text-red-300 dark:bg-red-950/40';
		return 'text-gray-600 bg-gray-100 dark:text-gray-300 dark:bg-gray-800';
	};
	const statusLabel = (status: string) => {
		if (status === 'ok') return 'разобрано';
		if (status === 'warning') return 'есть замечания';
		if (status === 'error') return 'ошибка';
		return 'обрабатывается';
	};
	const kindLabel = (kind: string) => {
		if (kind === 'cad') return 'CAD';
		if (kind === 'pdf') return 'PDF';
		if (kind === 'table') return 'таблица';
		return 'документ';
	};
	const formatNumber = (value: any, suffix = '') =>
		value === null || value === undefined || value === '' ? '—' : `${value}${suffix}`;
	const sourceReview = () => data?.source_review || null;
</script>

<div class="flex max-h-[88dvh] min-h-[26rem] flex-col text-gray-900 dark:text-gray-100">
	<div class="flex shrink-0 items-start justify-between gap-3 border-b border-gray-100 px-5 py-3 dark:border-gray-800">
		<div class="min-w-0">
			<div class="flex flex-wrap items-center gap-2">
				<button
					type="button"
					class="text-xs text-gray-500 transition hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200"
					on:click={() => dispatch('back')}
				>
					← К режимам
				</button>
				<span class="text-sm font-medium">Предварительная подготовка</span>
				<span class="rounded-full bg-gray-100 px-2 py-0.5 text-[0.7rem] text-gray-500 dark:bg-gray-800 dark:text-gray-300">
					{MODE_LABELS[mode?.id] || MODE_LABELS[data?.mode] || mode?.id || ''}
				</span>
			</div>
			<p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
				Согласуйте цель, ограничения и исходные данные до начала построения цепочки.
			</p>
		</div>
		<button
			type="button"
			aria-label="Закрыть"
			class="shrink-0 rounded-lg p-1 text-gray-500 transition hover:bg-gray-50 hover:text-gray-700 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-200"
			on:click={() => dispatch('close')}
		>
			<XMark className="size-4" />
		</button>
	</div>

	{#if loading}
		<div class="flex flex-1 items-center justify-center gap-2 px-5 py-10 text-sm text-gray-500 dark:text-gray-400">
			<Spinner className="size-4" /> Загружаем подготовку…
		</div>
	{:else if form}
		<div class="min-h-0 flex-1 overflow-y-auto px-5 py-4">
			{#if stage === 'form'}
				<div class="space-y-5">
					<div class="grid gap-4 md:grid-cols-2">
						<div class="space-y-2 md:col-span-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<label for="prep-goal" class="text-sm font-medium">Цель и желаемый результат</label>
								<label class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
									<input type="checkbox" bind:checked={form.discuss.goal} on:change={scheduleSave} />
									Обсудить подробнее
								</label>
							</div>
							<textarea
								id="prep-goal"
								class={areaClass}
								rows="3"
								placeholder="Например: определить, что выгоднее купить, а что произвести для изделия…"
								bind:value={form.goal}
								on:input={scheduleSave}
							></textarea>
						</div>

						<div class="space-y-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="text-sm font-medium">Критерий выбора</span>
								<label class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
									<input
										type="checkbox"
										bind:checked={form.discuss.criterion}
										on:change={scheduleSave}
									/>
									Обсудить подробнее
								</label>
							</div>
							<div class="flex flex-wrap gap-2">
								<label
									class="{radioClass} {form.criterion === 'price'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input type="radio" bind:group={form.criterion} value="price" on:change={scheduleSave} />
									Цена
								</label>
								<label
									class="{radioClass} {form.criterion === 'time'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input type="radio" bind:group={form.criterion} value="time" on:change={scheduleSave} />
									Срок
								</label>
							</div>
							<input
								class={inputClass}
								placeholder="Уточнение критерия, если нужно"
								bind:value={form.criterion_detail}
								on:input={scheduleSave}
							/>
						</div>

						<div class="space-y-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="text-sm font-medium">Ограничение по бюджету</span>
								<label class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
									<input type="checkbox" bind:checked={form.discuss.budget} on:change={scheduleSave} />
									Обсудить подробнее
								</label>
							</div>
							<div class="flex flex-wrap gap-2">
								<label
									class="{radioClass} {form.budget_mode === 'none'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input type="radio" bind:group={form.budget_mode} value="none" on:change={scheduleSave} />
									Без ограничения
								</label>
								<label
									class="{radioClass} {form.budget_mode === 'value'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input type="radio" bind:group={form.budget_mode} value="value" on:change={scheduleSave} />
									Не более, ₽
								</label>
							</div>
							{#if form.budget_mode === 'value'}
								<input
									type="number"
									min="0"
									step="1"
									class={inputClass}
									placeholder="Сумма бюджета"
									bind:value={form.budget_rub}
									on:input={scheduleSave}
								/>
							{/if}
						</div>

						<div class="space-y-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="text-sm font-medium">Предельный срок</span>
								<label class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
									<input type="checkbox" bind:checked={form.discuss.deadline} on:change={scheduleSave} />
									Обсудить подробнее
								</label>
							</div>
							<div class="flex flex-wrap gap-2">
								<label
									class="{radioClass} {form.deadline_mode === 'none'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input type="radio" bind:group={form.deadline_mode} value="none" on:change={scheduleSave} />
									Без ограничения
								</label>
								<label
									class="{radioClass} {form.deadline_mode === 'value'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input type="radio" bind:group={form.deadline_mode} value="value" on:change={scheduleSave} />
									Не более, дней
								</label>
							</div>
							{#if form.deadline_mode === 'value'}
								<input
									type="number"
									min="0"
									step="1"
									class={inputClass}
									placeholder="Число дней"
									bind:value={form.deadline_days}
									on:input={scheduleSave}
								/>
							{/if}
						</div>

						<div class="space-y-2 md:col-span-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="text-sm font-medium">Глубина раскрытия</span>
								<label class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
									<input type="checkbox" bind:checked={form.discuss.depth} on:change={scheduleSave} />
									Обсудить подробнее
								</label>
							</div>
							<p class="text-xs leading-relaxed text-gray-500 dark:text-gray-400">
								Начальная глубина — один уровень состава изделия. В обсуждении можно уточнить,
								какие элементы стоит покупать, а какие раскрывать.
							</p>
							<textarea
								class={areaClass}
								rows="2"
								placeholder="Что уже известно: например, этот элемент проще купить и не раскрывать"
								bind:value={form.depth_notes}
								on:input={scheduleSave}
							></textarea>
						</div>

						<div class="space-y-2 md:col-span-2">
							<label for="prep-description" class="text-sm font-medium">Начальное описание задачи</label>
							<textarea
								id="prep-description"
								class={areaClass}
								rows="3"
								placeholder="Необязательно: опишите словами, что хотите получить и что уже известно"
								bind:value={form.description}
								on:input={scheduleSave}
							></textarea>
						</div>
					</div>

					<div class="rounded-xl border border-gray-200 p-4 dark:border-gray-800">
						<div class="flex flex-wrap items-center justify-between gap-2">
							<div>
								<div class="text-sm font-medium">Исходные данные</div>
								<p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
									STEP/IGES, PDF, таблицы и документы. Нужен хотя бы файл или описание выше.
								</p>
							</div>
							<div class="flex items-center gap-2">
								<input
									bind:this={fileInput}
									type="file"
									multiple
									class="hidden"
									on:change={uploadSources}
								/>
								<button
									type="button"
									class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
									disabled={uploadBusy || reviewBusy}
									on:click={() => fileInput?.click()}
								>
									{uploadBusy ? 'Загружаем…' : 'Прикрепить файлы'}
								</button>
							</div>
						</div>

						{#if uploadBusy || reviewBusy}
							<div class="mt-3 flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
								<Spinner className="size-3.5" />
								{reviewBusy ? 'Проверяем и сверяем источники…' : 'Загружаем файлы…'}
							</div>
						{/if}

						{#if (data?.sources || []).length}
							<div class="mt-4 space-y-3">
								{#each data.sources as source (source.id)}
									<div class="rounded-xl border border-gray-200 p-3 dark:border-gray-800">
										<div class="flex flex-wrap items-start justify-between gap-2">
											<div class="min-w-0">
												<div class="truncate text-sm font-medium">{source.name}</div>
												<div class="mt-0.5 flex flex-wrap items-center gap-1.5 text-[0.7rem]">
													<span class="rounded-full bg-gray-100 px-2 py-0.5 text-gray-500 dark:bg-gray-800 dark:text-gray-300">
														{kindLabel(source.kind)}
													</span>
													<span class="rounded-full px-2 py-0.5 {statusTone(source.status)}">
														{statusLabel(source.status)}
													</span>
												</div>
											</div>
											<button
												type="button"
												class="text-xs text-gray-400 transition hover:text-red-600 disabled:opacity-40"
												disabled={sourceBusy === source.id || reviewBusy}
												on:click={() => removeSource(source.id)}
											>
												Удалить
											</button>
										</div>
										<p class="mt-2 text-xs leading-relaxed text-gray-600 dark:text-gray-300">
											{source.summary}
										</p>
										{#if (source.findings || []).length}
											<ul class="mt-2 space-y-1 text-xs">
												{#each source.findings as finding}
													<li
														class={finding.level === 'error'
															? 'text-red-600 dark:text-red-400'
															: finding.level === 'warning'
																? 'text-amber-700 dark:text-amber-300'
																: 'text-gray-500 dark:text-gray-400'}
													>
														• {finding.text}
													</li>
												{/each}
											</ul>
										{/if}
										{#if source.kind !== 'cad' && source.details?.preview}
											<details class="mt-2 text-xs text-gray-500 dark:text-gray-400">
												<summary class="cursor-pointer select-none">Показать фрагмент извлечённого текста</summary>
												<pre class="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded-lg bg-gray-50 p-2 dark:bg-gray-800/60">{source.details.preview}</pre>
											</details>
										{:else if source.kind === 'cad' && source.details}
											<details class="mt-2 text-xs text-gray-500 dark:text-gray-400">
												<summary class="cursor-pointer select-none">Показать структуру CAD</summary>
												<pre class="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-gray-50 p-2 dark:bg-gray-800/60">{JSON.stringify(source.details, null, 2)}</pre>
											</details>
										{/if}
										<div class="mt-3 flex flex-col gap-2 border-t border-gray-100 pt-2 dark:border-gray-800 sm:flex-row sm:items-center">
											<label class="flex shrink-0 items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
												<input
													type="checkbox"
													checked={Boolean(source.confirmed)}
													disabled={sourceBusy === source.id || source.status === 'pending'}
													on:change={(event) =>
														updateSource(source.id, {
															confirmed: (event.currentTarget as HTMLInputElement).checked
														})}
												/>
												Разбор подтверждён
											</label>
											<input
												class="min-w-0 flex-1 rounded-lg border border-gray-200 bg-transparent px-2 py-1 text-xs outline-hidden focus:border-blue-400 dark:border-gray-700"
												placeholder="Или напишите уточнение к разбору"
												value={source.user_note || ''}
												on:change={(event) =>
													updateSource(source.id, {
														user_note: (event.currentTarget as HTMLInputElement).value
													})}
											/>
										</div>
									</div>
								{/each}
							</div>
						{/if}

						{#if sourceReview()}
							<div class="mt-4 rounded-xl bg-gray-50 p-3 text-xs dark:bg-gray-800/50">
								<div class="flex flex-wrap items-center justify-between gap-2">
									<span class="font-medium">Сверка источников</span>
									{#if sourceReview().error}
										<button
											type="button"
											class="text-blue-600 hover:underline disabled:opacity-50 dark:text-blue-300"
											disabled={reviewBusy}
											on:click={runSourceReview}
										>
											Повторить сверку
										</button>
									{/if}
								</div>
								{#if sourceReview().error}
									<p class="mt-1 text-red-600 dark:text-red-400">
										Сверка не выполнена: {sourceReview().error}
									</p>
								{:else}
									{#if sourceReview().summary}
										<p class="mt-1 leading-relaxed text-gray-600 dark:text-gray-300">
											{sourceReview().summary}
										</p>
									{/if}
									{#if (sourceReview().contradictions || []).length}
										<div class="mt-2 text-amber-700 dark:text-amber-300">
											<div class="font-medium">Противоречия:</div>
											<ul class="mt-1 space-y-1">
												{#each sourceReview().contradictions as item}
													<li>• {typeof item === 'string' ? item : item.text}</li>
												{/each}
											</ul>
										</div>
									{/if}
									{#if (sourceReview().gaps || []).length}
										<div class="mt-2 text-gray-500 dark:text-gray-400">
											<div class="font-medium">Пробелы и замечания:</div>
											<ul class="mt-1 space-y-1">
												{#each sourceReview().gaps as item}
													<li>• {item}</li>
												{/each}
											</ul>
										</div>
									{/if}
								{/if}
							</div>
						{/if}
					</div>

					{#if showErrors && validationErrors.length}
						<div class="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
							<div class="font-medium">Чтобы начать обсуждение, заполните:</div>
							<ul class="mt-1 space-y-1">
								{#each validationErrors as error}
									<li>• {error}</li>
								{/each}
							</ul>
						</div>
					{/if}
				</div>
			{:else}
				<div class="grid gap-4 md:grid-cols-[minmax(0,1fr)_22rem]">
					<div class="flex min-h-[26rem] flex-col rounded-xl border border-gray-200 dark:border-gray-800">
						<div class="flex items-center justify-between border-b border-gray-100 px-3 py-2 dark:border-gray-800">
							<span class="text-sm font-medium">Обсуждение плана</span>
							<button
								type="button"
								class="text-xs text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200"
								on:click={backToForm}
							>
								К форме
							</button>
						</div>
						<div bind:this={messagesEl} class="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-3">
							{#if !(data?.messages || []).length}
								<div class="rounded-xl bg-gray-50 p-3 text-xs leading-relaxed text-gray-500 dark:bg-gray-800/50 dark:text-gray-400">
									Опишите, что для вас важно, или задайте вопрос по цели, ограничениям,
									глубине раскрытия и исходным данным. Ассистент поможет прийти к общему плану.
								</div>
							{/if}
							{#each data?.messages || [] as message}
								<div
									class="flex {message.role === 'user' ? 'justify-end' : 'justify-start'}"
								>
									<div
										class="max-w-[88%] whitespace-pre-wrap rounded-2xl px-3 py-2 text-xs leading-relaxed {message.role ===
										'user'
											? 'bg-blue-600 text-white'
											: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-200'}"
									>
										{message.content}
									</div>
								</div>
							{/each}
							{#if chatBusy}
								<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
									<Spinner className="size-3.5" /> Ассистент готовит ответ…
								</div>
							{/if}
						</div>
						<div class="border-t border-gray-100 p-3 dark:border-gray-800">
							<textarea
								class={areaClass}
								rows="2"
								placeholder="Напишите сообщение…"
								bind:value={chatInput}
								on:keydown={onChatKeydown}
								disabled={chatBusy}
							></textarea>
							<div class="mt-2 flex items-center justify-between gap-2">
								<span class="text-[0.7rem] text-gray-400 dark:text-gray-500">
									Enter — отправить, Shift+Enter — новая строка
								</span>
								<button
									type="button"
									class="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
									disabled={chatBusy || !chatInput.trim()}
									on:click={sendChatMessage}
								>
									{chatBusy ? 'Отправляем…' : 'Отправить'}
								</button>
							</div>
						</div>
					</div>

					<div class="space-y-3">
						<div class="rounded-xl border border-gray-200 p-3 text-xs dark:border-gray-800">
							<div class="font-medium">Исходные данные</div>
							<p class="mt-1 leading-relaxed text-gray-500 dark:text-gray-400">
								Файлов: {(data?.sources || []).length}.
								{#if (data?.sources || []).length}
									Подтверждено: {(data?.sources || []).length - unconfirmedSources} из {(data?.sources || []).length}.
								{/if}
								{#if (data?.sources || []).length && unconfirmedSources}
									<span class="text-amber-700 dark:text-amber-300">
										Откройте форму и подтвердите разбор источников перед утверждением плана.
									</span>
								{/if}
								{#if reviewError}
									<span class="text-red-600 dark:text-red-400">Сверка источников не выполнена.</span>
								{/if}
							</p>
							<button
								type="button"
								class="mt-2 text-blue-600 hover:underline dark:text-blue-300"
								on:click={backToForm}
							>
								Открыть форму и источники
							</button>
						</div>

						{#if plan}
							<div class="space-y-3 rounded-xl border border-gray-200 p-3 text-xs dark:border-gray-800">
								<div class="flex flex-wrap items-center justify-between gap-2">
									<span class="font-medium">Итоговый план</span>
									<span
										class="rounded-full px-2 py-0.5 text-[0.7rem] {plan.ready
											? 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-300'
											: 'bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300'}"
									>
										{plan.ready ? 'готов к утверждению' : 'нужно обсудить'}
									</span>
								</div>
								{#if plan.summary}
									<p class="whitespace-pre-wrap leading-relaxed text-gray-600 dark:text-gray-300">
										{plan.summary}
									</p>
								{/if}
								<div class="space-y-1 text-gray-600 dark:text-gray-300">
									<div><span class="text-gray-400 dark:text-gray-500">Цель:</span> {plan.goal || '—'}</div>
									<div><span class="text-gray-400 dark:text-gray-500">Критерий:</span> {plan.criterion || '—'}</div>
									<div>
										<span class="text-gray-400 dark:text-gray-500">Ограничения:</span>
										бюджет — {formatNumber(plan.constraints?.budget_rub, ' ₽')}, срок — {formatNumber(
											plan.constraints?.deadline_days,
											' дн.'
										)}
									</div>
									<div><span class="text-gray-400 dark:text-gray-500">Глубина:</span> {plan.depth || '—'}</div>
								</div>
								{#if (plan.decisions || []).length}
									<div>
										<div class="font-medium text-gray-600 dark:text-gray-300">Решения</div>
										<ul class="mt-1 space-y-1 text-gray-600 dark:text-gray-300">
											{#each plan.decisions as item}
												<li>• {item}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if (plan.source_findings || []).length}
									<div>
										<div class="font-medium text-gray-600 dark:text-gray-300">Выводы по источникам</div>
										<ul class="mt-1 space-y-1 text-gray-600 dark:text-gray-300">
											{#each plan.source_findings as item}
												<li>• {item}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if (plan.resolved_contradictions || []).length}
									<div>
										<div class="font-medium text-gray-600 dark:text-gray-300">Разрешённые противоречия</div>
										<ul class="mt-1 space-y-1 text-gray-600 dark:text-gray-300">
											{#each plan.resolved_contradictions as item}
												<li>• {item}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if (plan.gaps || []).length}
									<div>
										<div class="font-medium text-gray-600 dark:text-gray-300">Согласованные пробелы</div>
										<ul class="mt-1 space-y-1 text-gray-600 dark:text-gray-300">
											{#each plan.gaps as gap}
												<li>• {typeof gap === 'string' ? gap : `${gap.text}${gap.resolution ? `: ${gap.resolution}` : ''}`}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if (plan.open_issues || []).length}
									<div class="rounded-lg bg-amber-50 p-2 text-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
										<div class="font-medium">Осталось обсудить</div>
										<ul class="mt-1 space-y-1">
											{#each plan.open_issues as item}
												<li>• {item}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if !canApprove}
									<p class="text-[0.7rem] leading-relaxed text-gray-500 dark:text-gray-400">
										Чтобы утвердить план, разрешите оставшиеся вопросы, подтвердите разбор всех
										источников и убедитесь, что сверка источников выполнена.
									</p>
								{/if}
								<button
									type="button"
									class="w-full rounded-lg bg-blue-600 px-3 py-2 text-xs font-medium text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
									disabled={!canApprove || approveBusy}
									on:click={approvePlan}
								>
									{approveBusy ? 'Создаём чат…' : 'Утвердить план и создать чат'}
								</button>
							</div>
						{:else}
							<div class="rounded-xl border border-gray-200 p-3 text-xs dark:border-gray-800">
								<div class="font-medium">Итоговый план</div>
								<p class="mt-1 leading-relaxed text-gray-500 dark:text-gray-400">
									Когда обсуждение завершится, сформируйте план. Его нужно будет утвердить перед
									созданием чата.
								</p>
								<button
									type="button"
									class="mt-3 w-full rounded-lg border border-gray-200 px-3 py-2 text-xs font-medium text-gray-700 transition hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
									disabled={planBusy || chatBusy || pendingSources}
									on:click={formPlan}
								>
									{planBusy ? 'Формируем план…' : 'Сформировать план'}
								</button>
							</div>
						{/if}
					</div>
				</div>
			{/if}
		</div>

		{#if stage === 'form'}
			<div class="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-gray-100 px-5 py-3 dark:border-gray-800">
				<div class="text-xs text-gray-400 dark:text-gray-500">
					{#if saving}
						Сохраняем черновик…
					{:else if reviewBusy || uploadBusy}
						Проверяем источники…
					{:else}
						Черновик сохраняется автоматически.
					{/if}
				</div>
				<div class="flex items-center gap-2">
					<button
						type="button"
						class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium text-gray-700 transition hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
						disabled={saving}
						on:click={() => saveForm(true)}
					>
						Сохранить
					</button>
					<button
						type="button"
						class="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
						disabled={uploadBusy || reviewBusy || pendingSources}
						on:click={startDiscussion}
					>
						Начать обсуждение
					</button>
				</div>
			</div>
		{/if}
	{/if}
</div>

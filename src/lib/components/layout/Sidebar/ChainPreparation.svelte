<script lang="ts">
	import { createEventDispatcher, getContext, onDestroy, onMount, tick } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { uploadFile } from '$lib/apis/files';
	import {
		approveChainPreparation,
		addChainPreparationSources,
		deleteChainPreparationSource,
		getChainPreparation,
		planChainPreparation,
		reviewChainPreparationSources,
		startChainPreparationDiscussion,
		updateChainPreparationForm,
		updateChainPreparationSource
	} from '$lib/apis/chain/preparations';
	import type { ChainMode } from '$lib/chain/modes';
	import {
		isPreparationAnalysisCurrent,
		preparationAnalysisWarnings
	} from '$lib/chain/preparationAnalysis';

	import Chat from '$lib/components/chat/Chat.svelte';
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
	const discussClass =
		'rounded-full border px-2.5 py-1 text-[0.7rem] font-medium transition cursor-pointer select-none';

	const MODE_LABELS: Record<string, string> = {
		customer: 'Сторонний заказчик',
		state: 'Государство',
		'small-production': 'Малое производство'
	};

	const INITIAL_DISCUSSION_PROMPT =
		'Начни обсуждение плана: изучи форму и актуальный анализ технологической документации, затем задай только необходимые первые 1–3 вопроса через ask_user. Не переспрашивай явно указанные пользователем решения. Не пересказывай контекст и не пиши итоговый план.';

	let preparation: any = null;
	let data: any = null;
	let form: any = null;
	let loading = true;
	let stage: 'form' | 'discussion' = 'form';

	let saving = false;
	let savingPromise: Promise<boolean> | null = null;
	let uploadBusy = false;
	let reviewBusy = false;
	let analysisBusy = false;
	let sourceBusy: Record<string, boolean> = {};
	let pendingConfirm: Record<string, boolean> = {};
	let planBusy = false;
	let approveBusy = false;
	let discussionBusy = false;
	let showErrors = false;
	let showAnalysisWarning = false;

	let fileInput: HTMLInputElement;
	let saveTimer: ReturnType<typeof setTimeout> | null = null;
	let pollTimer: ReturnType<typeof setInterval> | null = null;
	let discussionTimer: ReturnType<typeof setInterval> | null = null;
	let initializing = true;

	let localUploads: Array<{ name: string; status: 'uploading' | 'uploaded' | 'error' }> = [];
	let cadTreeSource: any = null;
	let showCadJson = false;
	let discussionChatId = '';
	let discussionNeedsStart = false;
	let sourceUpdatePromises: Record<string, Promise<any>> = {};

	type PrepOptions = { keepForm?: boolean; keepStage?: boolean };

	const defaultForm = () => ({
		criterion: '',
		criterion_detail: '',
		budget_mode: '',
		budget_rub: null,
		deadline_mode: '',
		deadline_days: null,
		description: '',
		discuss: {
			criterion: false,
			budget: false,
			deadline: false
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

	const comparableForm = (raw: any) => {
		const value = normalizeLocalForm(raw);
		const numericValue = (field: 'budget_rub' | 'deadline_days') => {
			const current = value[field];
			if (current === null || current === undefined || current === '') return null;
			const parsed = Number(current);
			return Number.isFinite(parsed) ? parsed : null;
		};
		return {
			...value,
			budget_rub: numericValue('budget_rub'),
			deadline_days: numericValue('deadline_days')
		};
	};

	const applyPreparation = (res: any, options: PrepOptions = {}) => {
		if (!res) return;
		initializing = true;
		preparation = res;
		data = res.data || {};
		if (!options.keepForm) form = normalizeLocalForm(data.form);
		if (
			!options.keepStage &&
			data.analysis_current &&
			data.discussion_chat_id &&
			data.discussion_state?.has_messages
		) {
			stage = 'discussion';
		}
		tick().then(() => {
			initializing = false;
		});
	};

	const refreshPreparation = async () => {
		const res = await getChainPreparation(localStorage.token, preparationId);
		if (!res) return;
		preparation = res;
		data = res.data || {};
		if (!data.analysis_current && stage === 'discussion') {
			stage = 'form';
			stopDiscussionPolling();
		}
	};

	const loadPreparation = async () => {
		loading = true;
		try {
			const res = await getChainPreparation(localStorage.token, preparationId);
			if (!res) throw new Error('Подготовка не найдена');
			applyPreparation(res);
			if (res.data?.discussion_chat_id && res.data?.analysis_current) {
				stage = 'discussion';
				await ensureDiscussionChat();
			}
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
		stopPolling();
		stopDiscussionPolling();
		if (saveTimer) {
			clearTimeout(saveTimer);
			saveTimer = null;
			if (preparation?.status === 'draft' && form) saveForm(false);
		}
	});

	const formErrors = (currentForm: any, sources: any[]) => {
		const errors: string[] = [];
		const discuss = currentForm?.discuss || {};
		if (!discuss.criterion && !['price', 'time'].includes(currentForm?.criterion)) {
			errors.push('Выберите критерий «цена» или «срок» либо отметьте «Обсудить подробнее».');
		}
		if (!discuss.budget) {
			if (!['none', 'value'].includes(currentForm?.budget_mode)) {
				errors.push('Укажите бюджет, выберите «без ограничения» или «Обсудить подробнее».');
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
				errors.push(
					'Укажите предельный срок, выберите «без ограничения» или «Обсудить подробнее».'
				);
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
			errors.push('Приложите хотя бы один файл или опишите информацию, которой нет в файлах.');
		}
		return errors;
	};

	$: validationErrors = form ? formErrors(form, data?.sources || []) : [];
	$: sources = data?.sources || [];
	$: pendingSources = sources.some((source: any) => source.status === 'pending');
	$: failedSources = sources.some((source: any) => source.status === 'error');
	$: unconfirmedSources = sources.filter((source: any) => !source.confirmed).length;
	$: reviewError = Boolean(data?.source_review?.error);
	$: sourceReview = data?.source_review || null;
	$: analysisWarnings = preparationAnalysisWarnings(data);
	$: formChanged = Boolean(
		form &&
		data?.form &&
		JSON.stringify(comparableForm(form)) !== JSON.stringify(comparableForm(data.form))
	);
	$: sourceUpdateBusy = Object.values(sourceBusy).some(Boolean);
	$: analysisCurrent = isPreparationAnalysisCurrent(
		data,
		formChanged || sourceUpdateBusy || uploadBusy || pendingSources || reviewBusy || analysisBusy
	);
	$: plan = data?.plan || null;
	$: discussionState = data?.discussion_state || {
		has_messages: false,
		has_assistant: false,
		pending_question: false,
		generating: false,
		confirmed: false
	};
	$: canPlan = Boolean(
		analysisCurrent &&
		discussionState.confirmed &&
		!discussionState.pending_question &&
		!discussionState.generating
	);
	$: canApprove = Boolean(
		analysisCurrent &&
		plan &&
		canPlan &&
		!pendingSources &&
		!failedSources &&
		unconfirmedSources === 0 &&
		!reviewError
	);
	$: processingPercent = (() => {
		const active = sources.filter((source: any) => source.status === 'pending');
		if (!active.length) return 0;
		const total = active.reduce(
			(sum: number, source: any) => sum + (source.progress?.percent || 0),
			0
		);
		return Math.round(total / active.length);
	})();

	const formatError = (error: unknown) => (error instanceof Error ? error.message : `${error}`);

	const startPolling = () => {
		if (pollTimer) return;
		pollTimer = setInterval(async () => {
			try {
				await refreshPreparation();
				if (!(data?.sources || []).some((source: any) => source.status === 'pending')) {
					stopPolling();
				}
			} catch (error) {
				console.error(error);
			}
		}, 600);
	};

	const stopPolling = () => {
		if (pollTimer) {
			clearInterval(pollTimer);
			pollTimer = null;
		}
	};

	const startDiscussionPolling = () => {
		if (discussionTimer) return;
		discussionTimer = setInterval(async () => {
			try {
				await refreshPreparation();
			} catch (error) {
				console.error(error);
			}
		}, 1500);
	};

	const stopDiscussionPolling = () => {
		if (discussionTimer) {
			clearInterval(discussionTimer);
			discussionTimer = null;
		}
	};

	const scheduleSave = () => {
		if (initializing) return;
		if (saveTimer) clearTimeout(saveTimer);
		saveTimer = setTimeout(() => {
			saveForm(false);
		}, 700);
	};

	const saveForm = async (showToast = true) => {
		if (!preparation) return true;
		if (savingPromise) {
			try {
				await savingPromise;
			} catch {}
		}
		if (saveTimer) {
			clearTimeout(saveTimer);
			saveTimer = null;
		}
		const payload = JSON.parse(JSON.stringify(form));
		saving = true;
		const run = (async () => {
			try {
				const res = await updateChainPreparationForm(localStorage.token, preparation.id, payload);
				preparation = res;
				data = res.data;
				if (showToast) toast.success('Черновик сохранён');
				return true;
			} catch (error) {
				toast.error(formatError(error));
				return false;
			} finally {
				saving = false;
				savingPromise = null;
			}
		})();
		savingPromise = run;
		return run;
	};

	const toggleDiscuss = (key: 'criterion' | 'budget' | 'deadline') => {
		form.discuss[key] = !form.discuss[key];
		form = form;
		scheduleSave();
	};

	const ensureDiscussionChat = async () => {
		discussionBusy = true;
		try {
			const res = await startChainPreparationDiscussion(localStorage.token, preparation.id);
			if (res?.preparation) applyPreparation(res.preparation, { keepForm: true, keepStage: true });
			discussionChatId = res?.chat_id || res?.preparation?.data?.discussion_chat_id || '';
			discussionNeedsStart = Boolean(res?.needs_initial_prompt);
			startDiscussionPolling();
		} catch (error) {
			toast.error(formatError(error));
			throw error;
		} finally {
			discussionBusy = false;
		}
	};

	const startDiscussion = async () => {
		showErrors = true;
		if (
			validationErrors.length ||
			!analysisCurrent ||
			pendingSources ||
			reviewBusy ||
			uploadBusy ||
			sources.some((source: any) => source.status === 'error')
		)
			return;
		const saved = await saveForm(false);
		if (!saved || !isPreparationAnalysisCurrent(data)) return;
		if (analysisWarnings.length) {
			showAnalysisWarning = true;
			return;
		}
		await continueToDiscussion();
	};

	const continueToDiscussion = async () => {
		showAnalysisWarning = false;
		if (!isPreparationAnalysisCurrent(data)) {
			toast.error('Данные изменились. Запустите анализ технологической документации ещё раз.');
			return;
		}
		try {
			stage = 'discussion';
			await ensureDiscussionChat();
			await tick();
		} catch (error) {
			stage = 'form';
		}
	};

	const backToForm = () => {
		stopDiscussionPolling();
		stage = 'form';
	};

	const uploadSources = async (event: Event) => {
		const input = event.currentTarget as HTMLInputElement;
		const files = Array.from(input.files || []);
		input.value = '';
		if (!files.length || uploadBusy) return;
		uploadBusy = true;
		localUploads = files.map((file) => ({ name: file.name, status: 'uploading' }));

		const results = await Promise.all(
			files.map(async (file, index) => {
				try {
					const isCad = /\.(stp|step|igs|iges)$/i.test(file.name);
					const uploaded = await uploadFile(localStorage.token, file, null, !isCad, false);
					if (!uploaded?.id) throw new Error(uploaded?.error || 'Файл не загружен');
					localUploads[index] = { ...localUploads[index], status: 'uploaded' };
					localUploads = localUploads;
					return uploaded.id as string;
				} catch (error) {
					localUploads[index] = { ...localUploads[index], status: 'error' };
					localUploads = localUploads;
					toast.error(`${file.name}: ${formatError(error)}`);
					return null;
				}
			})
		);

		const fileIds = results.filter((id): id is string => Boolean(id));
		if (!fileIds.length) {
			uploadBusy = false;
			localUploads = [];
			return;
		}

		reviewBusy = true;
		try {
			const request = addChainPreparationSources(localStorage.token, preparation.id, fileIds);
			startPolling();
			const res = await request;
			stopPolling();
			applyPreparation(res, { keepForm: true, keepStage: true });
			await refreshPreparation();
		} catch (error) {
			stopPolling();
			toast.error(formatError(error));
		} finally {
			stopPolling();
			reviewBusy = false;
			uploadBusy = false;
			localUploads = [];
		}
	};

	const runSourceReview = async () => {
		if (analysisBusy || reviewBusy || uploadBusy || pendingSources || validationErrors.length)
			return;
		analysisBusy = true;
		try {
			await Promise.allSettled(Object.values(sourceUpdatePromises));
			if (!(await saveForm(false))) return;
			const res = await reviewChainPreparationSources(localStorage.token, preparation.id);
			applyPreparation(res, { keepForm: true, keepStage: true });
			if (!res?.data?.analysis_current) {
				await refreshPreparation();
				throw new Error(
					'Исходные данные изменились во время анализа. Проверьте их и запустите анализ ещё раз.'
				);
			}
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			analysisBusy = false;
		}
	};

	const updateSource = async (
		fileId: string,
		payload: { confirmed?: boolean; user_note?: string }
	) => {
		sourceBusy = { ...sourceBusy, [fileId]: true };
		if ('confirmed' in payload) {
			pendingConfirm = { ...pendingConfirm, [fileId]: Boolean(payload.confirmed) };
			data = {
				...data,
				sources: (data?.sources || []).map((item: any) =>
					item.id === fileId ? { ...item, confirmed: Boolean(payload.confirmed) } : item
				)
			};
		}
		try {
			const request = updateChainPreparationSource(
				localStorage.token,
				preparation.id,
				fileId,
				payload
			);
			sourceUpdatePromises[fileId] = request;
			const res = await request;
			applyPreparation(res, { keepForm: true, keepStage: true });
		} catch (error) {
			toast.error(formatError(error));
			if ('confirmed' in payload) await refreshPreparation().catch(() => {});
		} finally {
			delete sourceUpdatePromises[fileId];
			const nextBusy = { ...sourceBusy };
			delete nextBusy[fileId];
			sourceBusy = nextBusy;
			const nextConfirm = { ...pendingConfirm };
			delete nextConfirm[fileId];
			pendingConfirm = nextConfirm;
		}
	};

	const removeSource = async (fileId: string) => {
		sourceBusy = { ...sourceBusy, [fileId]: true };
		try {
			const res = await deleteChainPreparationSource(localStorage.token, preparation.id, fileId);
			applyPreparation(res, { keepForm: true, keepStage: true });
		} catch (error) {
			toast.error(formatError(error));
		} finally {
			const nextBusy = { ...sourceBusy };
			delete nextBusy[fileId];
			sourceBusy = nextBusy;
		}
	};

	const formPlan = async () => {
		if (planBusy || !canPlan) return;
		planBusy = true;
		try {
			const res = await planChainPreparation(localStorage.token, preparation.id);
			applyPreparation(res, { keepForm: true, keepStage: true });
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
		if (status === 'ok')
			return 'text-green-700 bg-green-50 dark:text-green-300 dark:bg-green-950/40';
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

	const cadTreeRows = (source: any) => {
		const details = source?.details || {};
		const assembly = details.assembly || {};
		const root = assembly.root || details.product_name || source?.name || 'Изделие';
		const rows: Array<{
			depth: number;
			label: string;
			meta: string;
			kind: 'root' | 'part';
		}> = [
			{
				depth: 0,
				label: root,
				meta: assembly.is_assembly ? 'сборка' : 'деталь',
				kind: 'root'
			}
		];
		const components = Array.isArray(assembly.components) ? assembly.components : [];
		for (const component of components) {
			const parts: string[] = [];
			if (component.quantity !== undefined && component.quantity !== null) {
				parts.push(`×${component.quantity}`);
			}
			if (component.density_g_cm3 !== undefined && component.density_g_cm3 !== null) {
				parts.push(`${component.density_g_cm3} г/см³`);
			}
			const material = component.material_named;
			if (Array.isArray(material) && material.length) parts.push(material.join(', '));
			else if (typeof material === 'string' && material) parts.push(material);
			rows.push({
				depth: 1,
				label: component.name || 'Без названия',
				meta: parts.join(' · '),
				kind: 'part'
			});
		}
		return rows;
	};
</script>

<div class="flex max-h-[90dvh] min-h-[26rem] flex-col text-gray-900 dark:text-gray-100">
	<div
		class="flex shrink-0 items-start justify-between gap-3 border-b border-gray-100 px-5 py-3 dark:border-gray-800"
	>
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
				<span
					class="rounded-full bg-gray-100 px-2 py-0.5 text-[0.7rem] text-gray-500 dark:bg-gray-800 dark:text-gray-300"
				>
					{MODE_LABELS[mode?.id] || MODE_LABELS[data?.mode] || mode?.id || ''}
				</span>
			</div>
			<p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
				Уточните критерий, ограничения и исходные данные до начала построения цепочки.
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
		<div
			class="flex flex-1 items-center justify-center gap-2 px-5 py-10 text-sm text-gray-500 dark:text-gray-400"
		>
			<Spinner className="size-4" /> Загружаем подготовку…
		</div>
	{:else if form}
		<div class="min-h-0 flex-1 overflow-y-auto px-5 py-4">
			{#if stage === 'form'}
				<div class="space-y-5">
					<div
						class="rounded-xl bg-blue-50/60 px-3 py-2 text-xs leading-relaxed text-blue-900 dark:bg-blue-950/20 dark:text-blue-100"
					>
						<p>
							<span class="font-medium">Сомневаетесь в пункте?</span>
							Нажмите «Обсудить подробнее»: ассистент задаст уточняющие вопросы с вариантами ответа и
							поможет выбрать. Если пункт заполнен, ваше значение станет основой для обсуждения.
						</p>
					</div>

					<div class="grid gap-4 md:grid-cols-2">
						<div class="space-y-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="text-sm font-medium">Критерий выбора</span>
								<button
									type="button"
									class="{discussClass} {form.discuss.criterion
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-500 hover:border-gray-300 hover:text-gray-700 dark:border-gray-700 dark:text-gray-400 dark:hover:text-gray-200'}"
									aria-pressed={form.discuss.criterion}
									title="Отметьте, если хотите обсудить критерий с ассистентом — он задаст вопросы и поможет выбрать"
									on:click={() => toggleDiscuss('criterion')}
								>
									{form.discuss.criterion ? 'Обсудим подробнее ✓' : 'Обсудить подробнее'}
								</button>
							</div>
							<div class="flex flex-wrap gap-2">
								<label
									class="{radioClass} {form.criterion === 'price'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input
										type="radio"
										bind:group={form.criterion}
										value="price"
										on:change={scheduleSave}
									/>
									Цена
								</label>
								<label
									class="{radioClass} {form.criterion === 'time'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input
										type="radio"
										bind:group={form.criterion}
										value="time"
										on:change={scheduleSave}
									/>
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
								<button
									type="button"
									class="{discussClass} {form.discuss.budget
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-500 hover:border-gray-300 hover:text-gray-700 dark:border-gray-700 dark:text-gray-400 dark:hover:text-gray-200'}"
									aria-pressed={form.discuss.budget}
									title="Отметьте, если хотите обсудить бюджет с ассистентом — он задаст вопросы и поможет выбрать"
									on:click={() => toggleDiscuss('budget')}
								>
									{form.discuss.budget ? 'Обсудим подробнее ✓' : 'Обсудить подробнее'}
								</button>
							</div>
							<div class="flex flex-wrap gap-2">
								<label
									class="{radioClass} {form.budget_mode === 'none'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input
										type="radio"
										bind:group={form.budget_mode}
										value="none"
										on:change={scheduleSave}
									/>
									Без ограничения
								</label>
								<label
									class="{radioClass} {form.budget_mode === 'value'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input
										type="radio"
										bind:group={form.budget_mode}
										value="value"
										on:change={scheduleSave}
									/>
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
								<button
									type="button"
									class="{discussClass} {form.discuss.deadline
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-500 hover:border-gray-300 hover:text-gray-700 dark:border-gray-700 dark:text-gray-400 dark:hover:text-gray-200'}"
									aria-pressed={form.discuss.deadline}
									title="Отметьте, если хотите обсудить срок с ассистентом — он задаст вопросы и поможет выбрать"
									on:click={() => toggleDiscuss('deadline')}
								>
									{form.discuss.deadline ? 'Обсудим подробнее ✓' : 'Обсудить подробнее'}
								</button>
							</div>
							<div class="flex flex-wrap gap-2">
								<label
									class="{radioClass} {form.deadline_mode === 'none'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input
										type="radio"
										bind:group={form.deadline_mode}
										value="none"
										on:change={scheduleSave}
									/>
									Без ограничения
								</label>
								<label
									class="{radioClass} {form.deadline_mode === 'value'
										? 'border-blue-400 bg-blue-50 text-blue-700 dark:border-blue-500 dark:bg-blue-950/40 dark:text-blue-200'
										: 'border-gray-200 text-gray-600 dark:border-gray-700 dark:text-gray-300'}"
								>
									<input
										type="radio"
										bind:group={form.deadline_mode}
										value="value"
										on:change={scheduleSave}
									/>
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
							<label for="prep-description" class="text-sm font-medium">
								Информация, которую нельзя получить из файлов
							</label>
							<p class="text-xs leading-relaxed text-gray-500 dark:text-gray-400">
								Напишите то, чего нет в исходных данных и что важно знать. Цель продукта — построить
								кооперационную цепочку; подробные вопросы о глубине раскрытия, покупке и
								производстве обсудим с ассистентом на следующем шаге.
							</p>
							<textarea
								id="prep-description"
								class={areaClass}
								rows="3"
								placeholder="Например: изделие состоит из пластика; этот узел проще купить; есть известный поставщик…"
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
									Можно выбрать сразу несколько файлов: STEP/IGES, PDF, таблицы и документы. Они
									обрабатываются параллельно. Нужен хотя бы файл или описание выше.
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
									disabled={uploadBusy || reviewBusy || analysisBusy}
									on:click={() => fileInput?.click()}
								>
									{uploadBusy ? 'Загружаем…' : 'Прикрепить файлы'}
								</button>
							</div>
						</div>

						{#if localUploads.length}
							<div class="mt-3 space-y-1.5">
								{#each localUploads as item}
									<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
										{#if item.status === 'uploading'}
											<Spinner className="size-3" />
										{/if}
										<span class="truncate">{item.name}</span>
										<span class="shrink-0">
											{item.status === 'uploading'
												? 'загружается…'
												: item.status === 'uploaded'
													? 'загружен'
													: 'ошибка загрузки'}
										</span>
									</div>
								{/each}
							</div>
						{/if}

						{#if uploadBusy || reviewBusy || pendingSources}
							<div class="mt-3 space-y-1.5">
								<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
									<Spinner className="size-3.5" />
									<span>
										{reviewBusy || pendingSources
											? `Обрабатываем и сверяем источники${processingPercent ? ` — ${processingPercent}%` : '…'}`
											: 'Загружаем файлы…'}
									</span>
								</div>
								{#if processingPercent}
									<div
										class="h-1.5 w-full overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800"
									>
										<div
											class="h-full rounded-full bg-blue-500 transition-all"
											style="width: {processingPercent}%"
										></div>
									</div>
								{/if}
							</div>
						{/if}

						{#if sources.length}
							<div class="mt-4 space-y-3">
								{#each sources as source (source.id)}
									<div class="rounded-xl border border-gray-200 p-3 dark:border-gray-800">
										<div class="flex flex-wrap items-start justify-between gap-2">
											<div class="min-w-0">
												<div class="truncate text-sm font-medium">{source.name}</div>
												<div class="mt-0.5 flex flex-wrap items-center gap-1.5 text-[0.7rem]">
													<span
														class="rounded-full bg-gray-100 px-2 py-0.5 text-gray-500 dark:bg-gray-800 dark:text-gray-300"
													>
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
												disabled={sourceBusy[source.id] || reviewBusy || analysisBusy}
												on:click={() => removeSource(source.id)}
											>
												Удалить
											</button>
										</div>

										{#if source.status === 'pending' || (source.progress && (source.progress.percent ?? 100) < 100)}
											<div class="mt-2 space-y-1">
												<div
													class="flex items-center justify-between gap-2 text-[0.7rem] text-gray-500 dark:text-gray-400"
												>
													<span>{source.progress?.label || 'Обрабатываем файл…'}</span>
													<span>{source.progress?.percent ?? 0}%</span>
												</div>
												<div
													class="h-1.5 w-full overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800"
												>
													<div
														class="h-full rounded-full bg-blue-500 transition-all"
														style="width: {source.progress?.percent ?? 0}%"
													></div>
												</div>
											</div>
										{/if}

										{#if source.summary}
											<p class="mt-2 text-xs leading-relaxed text-gray-600 dark:text-gray-300">
												{source.summary}
											</p>
										{/if}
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
												<summary class="cursor-pointer select-none"
													>Показать фрагмент извлечённого текста</summary
												>
												<pre
													class="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded-lg bg-gray-50 p-2 dark:bg-gray-800/60">{source
														.details.preview}</pre>
											</details>
										{:else if source.kind === 'cad' && source.details}
											<button
												type="button"
												class="mt-2 rounded-lg border border-gray-200 px-2.5 py-1 text-xs text-gray-600 transition hover:bg-gray-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
												on:click={() => {
													cadTreeSource = source;
													showCadJson = false;
												}}
											>
												Показать структуру CAD
											</button>
										{/if}
										<div
											class="mt-3 flex flex-col gap-2 border-t border-gray-100 pt-2 dark:border-gray-800 sm:flex-row sm:items-center"
										>
											<label
												class="flex shrink-0 items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300"
											>
												<input
													type="checkbox"
													checked={source.id in pendingConfirm
														? pendingConfirm[source.id]
														: Boolean(source.confirmed)}
													disabled={sourceBusy[source.id] ||
														analysisBusy ||
														source.status === 'pending' ||
														source.status === 'error'}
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
												disabled={sourceBusy[source.id] || analysisBusy || reviewBusy}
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

						<div class="mt-4 rounded-xl bg-gray-50 p-3 text-xs dark:bg-gray-800/50">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="font-medium">Анализ технологической документации</span>
								<span
									class="rounded-full px-2 py-0.5 {analysisCurrent
										? 'bg-green-100 text-green-700 dark:bg-green-950/50 dark:text-green-300'
										: 'bg-amber-100 text-amber-700 dark:bg-amber-950/50 dark:text-amber-300'}"
								>
									{analysisBusy
										? 'выполняется'
										: sourceReview?.error
											? 'ошибка'
											: analysisCurrent
												? 'актуален'
												: sourceReview
													? 'устарел'
													: 'не запускался'}
								</span>
							</div>
							{#if sourceReview?.error}
								<p class="mt-2 text-red-600 dark:text-red-400">
									Предыдущий анализ не выполнен: {sourceReview.error}
								</p>
							{:else if sourceReview?.summary}
								<p class="mt-2 leading-relaxed text-gray-600 dark:text-gray-300">
									{sourceReview.summary}
								</p>
								{#if (sourceReview.contradictions || []).length}
									<div class="mt-2 text-amber-700 dark:text-amber-300">
										<div class="font-medium">Расхождения:</div>
										<ul class="mt-1 space-y-1">
											{#each sourceReview.contradictions as item}
												<li>• {typeof item === 'string' ? item : item.text}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if (sourceReview.gaps || []).length}
									<div class="mt-2 text-gray-500 dark:text-gray-400">
										<div class="font-medium">Пробелы и замечания:</div>
										<ul class="mt-1 space-y-1">
											{#each sourceReview.gaps as item}
												<li>• {item}</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if (sourceReview.checks || []).length}
									<div class="mt-2 text-gray-500 dark:text-gray-400">
										<div class="font-medium">Проверки:</div>
										<ul class="mt-1 space-y-1">
											{#each sourceReview.checks as item}
												<li>• {item}</li>
											{/each}
										</ul>
									</div>
								{/if}
							{:else}
								<p class="mt-2 leading-relaxed text-gray-500 dark:text-gray-400">
									Анализируйте заполненную форму, пользовательские уточнения и приложенные
									документы. После любого изменения запустите анализ повторно.
								</p>
							{/if}
							{#if !analysisCurrent && sourceReview && !sourceReview.error}
								<p class="mt-2 text-amber-700 dark:text-amber-300">
									Входные данные изменились. Обсуждение снова станет доступно после нового анализа.
								</p>
							{/if}
							{#if validationErrors.length}
								<p class="mt-2 text-red-600 dark:text-red-400">
									Перед анализом заполните обязательные поля: {validationErrors.join(' ')}
								</p>
							{/if}
							<button
								type="button"
								class="mt-3 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
								disabled={analysisBusy ||
									reviewBusy ||
									saving ||
									uploadBusy ||
									pendingSources ||
									sourceUpdateBusy ||
									validationErrors.length > 0}
								on:click={runSourceReview}
							>
								{analysisBusy
									? 'Анализируем…'
									: sourceReview
										? 'Запустить анализ заново'
										: 'Запустить анализ'}
							</button>
						</div>
					</div>

					{#if showErrors && validationErrors.length}
						<div
							class="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
						>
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
				<div class="grid gap-4 lg:grid-cols-[minmax(0,1fr)_21rem]">
					<div
						class="flex min-h-[28rem] flex-col rounded-xl border border-gray-200 dark:border-gray-800"
					>
						<div
							class="flex items-center justify-between border-b border-gray-100 px-3 py-2 dark:border-gray-800"
						>
							<div>
								<span class="text-sm font-medium">Обсуждение плана</span>
							</div>
							<button
								type="button"
								class="text-xs text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200"
								on:click={backToForm}
							>
								К форме
							</button>
						</div>
						{#if discussionBusy && !discussionChatId}
							<div
								class="flex flex-1 items-center justify-center gap-2 px-3 py-10 text-xs text-gray-500 dark:text-gray-400"
							>
								<Spinner className="size-4" /> Готовим чат обсуждения…
							</div>
						{:else if discussionChatId}
							<div class="h-[58dvh] min-h-[24rem] min-w-0 overflow-hidden">
								<Chat
									embedded={true}
									hideEmbeddedHeader={true}
									chatIdProp={discussionChatId}
									autoStartPrompt={discussionNeedsStart ? INITIAL_DISCUSSION_PROMPT : ''}
									embeddedChats={[]}
									embeddedDraftKey={''}
								/>
							</div>
						{:else}
							<div
								class="flex flex-1 items-center justify-center px-3 py-10 text-xs text-gray-500 dark:text-gray-400"
							>
								Чат обсуждения ещё не создан.
							</div>
						{/if}
					</div>

					<div class="space-y-3">
						<div class="rounded-xl border border-gray-200 p-3 text-xs dark:border-gray-800">
							<div class="font-medium">Исходные данные</div>
							<p class="mt-1 leading-relaxed text-gray-500 dark:text-gray-400">
								Файлов: {sources.length}.
								{#if sources.length}
									Подтверждено: {sources.length - unconfirmedSources} из {sources.length}.
								{/if}
								{#if sources.length && unconfirmedSources}
									<span class="text-amber-700 dark:text-amber-300">
										Откройте форму и подтвердите разбор источников перед утверждением плана.
									</span>
								{/if}
								{#if reviewError}
									<span class="text-red-600 dark:text-red-400"
										>Анализ документации не выполнен.</span
									>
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

						{#if plan && !planBusy}
							<div
								class="space-y-3 rounded-xl border border-gray-200 p-3 text-xs dark:border-gray-800"
							>
								<div class="flex flex-wrap items-center justify-between gap-2">
									<span class="font-medium">Итоговый план</span>
								</div>
								{#if plan.summary}
									<p class="whitespace-pre-wrap leading-relaxed text-gray-600 dark:text-gray-300">
										{plan.summary}
									</p>
								{/if}
								<div class="space-y-1 text-gray-600 dark:text-gray-300">
									<div>
										<span class="text-gray-400 dark:text-gray-500">Критерий:</span>
										{plan.criterion || '—'}
									</div>
									<div>
										<span class="text-gray-400 dark:text-gray-500">Ограничения:</span>
										бюджет — {plan.constraints?.budget_rub == null
											? 'без ограничения'
											: formatNumber(plan.constraints.budget_rub, ' ₽')}, срок — {plan.constraints
											?.deadline_days == null
											? 'без ограничения'
											: formatNumber(plan.constraints.deadline_days, ' дн.')}
									</div>
									<div>
										<span class="text-gray-400 dark:text-gray-500">Глубина:</span>
										{plan.depth || '—'}
									</div>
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
								{#if (plan.gaps || []).length}
									<div>
										<div class="font-medium text-gray-600 dark:text-gray-300">
											Согласованные пробелы
										</div>
										<ul class="mt-1 space-y-1 text-gray-600 dark:text-gray-300">
											{#each plan.gaps as gap}
												<li>
													• {typeof gap === 'string'
														? gap
														: `${gap.text}${gap.resolution ? `: ${gap.resolution}` : ''}`}
												</li>
											{/each}
										</ul>
									</div>
								{/if}
								{#if !canApprove}
									<p class="text-[0.7rem] leading-relaxed text-gray-500 dark:text-gray-400">
										Подтвердите разбор файлов и выполните актуальный анализ технологической
										документации.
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
								{#if planBusy}
									<div class="mt-2 space-y-2">
										<div class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
											<Spinner className="size-3.5" /> Формируем итоговый план по обсуждению…
										</div>
										<div
											class="h-1.5 w-full overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800"
										>
											<div class="h-full w-1/2 animate-pulse rounded-full bg-blue-500"></div>
										</div>
										<p class="text-[0.7rem] leading-relaxed text-gray-400 dark:text-gray-500">
											Кнопка утверждения появится после завершения формирования плана.
										</p>
									</div>
								{:else if canPlan}
									<p class="mt-1 leading-relaxed text-gray-500 dark:text-gray-400">
										Вы подтвердили общее понимание. Сформируйте итоговый план построения цепочки.
									</p>
									<button
										type="button"
										class="mt-3 w-full rounded-lg border border-gray-200 px-3 py-2 text-xs font-medium text-gray-700 transition hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
										on:click={formPlan}
									>
										Сформировать план
									</button>
								{:else}
									<p class="mt-1 leading-relaxed text-gray-500 dark:text-gray-400">
										{#if discussionState.generating}
											Ассистент готовит ответ…
										{:else if discussionState.pending_question}
											Ответьте на вопросы ассистента — после этого можно будет сформировать план.
										{:else}
											Обсудите решения и подтвердите общее понимание плана.
										{/if}
									</p>
								{/if}
							</div>
						{/if}
					</div>
				</div>
			{/if}
		</div>

		{#if stage === 'form'}
			<div
				class="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-gray-100 px-5 py-3 dark:border-gray-800"
			>
				<div class="text-xs text-gray-400 dark:text-gray-500">
					{#if saving}
						Сохраняем черновик…
					{:else if analysisBusy}
						Анализируем технологическую документацию…
					{:else if reviewBusy || uploadBusy || pendingSources}
						Обрабатываем данные…
					{:else if !analysisCurrent}
						Сначала запустите анализ текущих данных.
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
						disabled={!analysisCurrent ||
							validationErrors.length > 0 ||
							saving ||
							uploadBusy ||
							reviewBusy ||
							pendingSources ||
							failedSources ||
							sourceUpdateBusy}
						on:click={startDiscussion}
					>
						Обсудить подробнее →
					</button>
				</div>
			</div>
		{/if}
	{/if}
</div>

{#if showAnalysisWarning}
	<div
		class="fixed inset-0 z-[10000] flex items-center justify-center bg-black/40 p-4"
		role="presentation"
		on:click|self={() => (showAnalysisWarning = false)}
	>
		<div
			class="flex max-h-[85dvh] w-full max-w-xl flex-col rounded-2xl bg-white text-gray-900 shadow-2xl dark:bg-gray-900 dark:text-gray-100"
			role="dialog"
			aria-modal="true"
			aria-labelledby="preparation-analysis-warning-title"
		>
			<div class="border-b border-gray-100 px-5 py-4 dark:border-gray-800">
				<h2 id="preparation-analysis-warning-title" class="text-sm font-semibold">
					В анализе есть замечания
				</h2>
				<p class="mt-1 text-xs leading-relaxed text-gray-500 dark:text-gray-400">
					Рекомендуем дополнить исходные данные, проверить расхождения и подтвердить разбор файлов,
					затем запустить анализ повторно. Можно продолжить обсуждение и сейчас.
				</p>
			</div>
			<ul
				class="min-h-0 space-y-2 overflow-y-auto px-5 py-4 text-xs text-amber-800 dark:text-amber-200"
			>
				{#each analysisWarnings as warning}
					<li class="rounded-lg bg-amber-50 px-3 py-2 dark:bg-amber-950/40">{warning}</li>
				{/each}
			</ul>
			<div
				class="flex flex-wrap justify-end gap-2 border-t border-gray-100 px-5 py-3 dark:border-gray-800"
			>
				<button
					type="button"
					class="rounded-lg border border-gray-200 px-3 py-2 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
					on:click={() => (showAnalysisWarning = false)}
				>
					Вернуться к данным
				</button>
				<button
					type="button"
					class="rounded-lg bg-blue-600 px-3 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
					disabled={discussionBusy}
					on:click={continueToDiscussion}
				>
					{discussionBusy ? 'Открываем чат…' : 'Продолжить обсуждение'}
				</button>
			</div>
		</div>
	</div>
{/if}

{#if cadTreeSource}
	<div
		class="fixed inset-0 z-[10000] flex items-center justify-center bg-black/40 p-4"
		role="presentation"
		on:click|self={() => (cadTreeSource = null)}
	>
		<div
			class="flex max-h-[85dvh] w-full max-w-2xl flex-col rounded-2xl bg-white text-gray-900 shadow-2xl dark:bg-gray-900 dark:text-gray-100"
			role="dialog"
			aria-modal="true"
			aria-label="Структура CAD"
		>
			<div
				class="flex items-start justify-between gap-3 border-b border-gray-100 px-4 py-3 dark:border-gray-800"
			>
				<div class="min-w-0">
					<div class="text-sm font-medium">Структура CAD</div>
					<div class="truncate text-xs text-gray-500 dark:text-gray-400">{cadTreeSource.name}</div>
				</div>
				<button
					type="button"
					aria-label="Закрыть структуру CAD"
					class="rounded-lg p-1 text-gray-500 transition hover:bg-gray-50 hover:text-gray-700 dark:text-gray-400 dark:hover:bg-gray-800"
					on:click={() => (cadTreeSource = null)}
				>
					<XMark className="size-4" />
				</button>
			</div>
			<div class="min-h-0 flex-1 overflow-y-auto px-4 py-4">
				<div class="space-y-1.5">
					{#each cadTreeRows(cadTreeSource) as row, index}
						<div
							class="flex items-start gap-2 rounded-lg border border-gray-100 px-2.5 py-2 text-xs dark:border-gray-800 {row.kind ===
							'root'
								? 'bg-blue-50/70 font-medium dark:bg-blue-950/20'
								: 'ml-5 bg-gray-50/60 dark:bg-gray-800/40'}"
						>
							<span class="shrink-0 select-none text-gray-400 dark:text-gray-500">
								{row.kind === 'root'
									? '▣'
									: index === cadTreeRows(cadTreeSource).length - 1
										? '└─'
										: '├─'}
							</span>
							<div class="min-w-0">
								<div class="break-words">{row.label}</div>
								{#if row.meta}
									<div class="mt-0.5 text-[0.7rem] text-gray-500 dark:text-gray-400">
										{row.meta}
									</div>
								{/if}
							</div>
						</div>
					{/each}
				</div>
				{#if cadTreeSource.summary}
					<p class="mt-3 text-xs leading-relaxed text-gray-500 dark:text-gray-400">
						{cadTreeSource.summary}
					</p>
				{/if}
				<button
					type="button"
					class="mt-3 text-xs text-blue-600 hover:underline dark:text-blue-300"
					on:click={() => (showCadJson = !showCadJson)}
				>
					{showCadJson ? 'Скрыть JSON разбора' : 'Показать JSON разбора'}
				</button>
				{#if showCadJson}
					<pre
						class="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-gray-50 p-2 text-[0.7rem] dark:bg-gray-800/60">{JSON.stringify(
							cadTreeSource.details,
							null,
							2
						)}</pre>
				{/if}
			</div>
		</div>
	</div>
{/if}

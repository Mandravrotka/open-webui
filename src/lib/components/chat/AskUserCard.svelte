<script lang="ts">
	import { createEventDispatcher, getContext, tick } from 'svelte';
	import { onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { settings } from '$lib/stores';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import { optionSelection, type AskUserDraftAnswer, type AskUserOption } from './askUserCard';

	const i18n: Writable<i18nType> = getContext('i18n');
	const dispatch = createEventDispatcher();

	type AskUserQuestion = {
		id: string;
		header: string;
		question: string;
		options: AskUserOption[];
		allow_other?: boolean;
	};

	type DraftAnswer = AskUserDraftAnswer;

	export let show = false;
	export let questions: AskUserQuestion[] = [];
	export let allowOther = true;
	export let timeoutMs: number | null = null;

	let answers: Record<string, DraftAnswer> = {};
	let questionIndex = 0;
	let wasOpen = false;
	let timeoutHandle: ReturnType<typeof setTimeout> | null = null;
	let otherAnswerInput: HTMLInputElement;

	const clearAutoCancel = () => {
		if (timeoutHandle) {
			clearTimeout(timeoutHandle);
			timeoutHandle = null;
		}
	};

	const cancel = () => {
		clearAutoCancel();
		show = false;
		dispatch('cancel');
	};

	$: if (show && !wasOpen) {
		answers = {};
		questionIndex = 0;
		wasOpen = true;
		clearAutoCancel();
		if (typeof timeoutMs === 'number' && timeoutMs > 0) {
			timeoutHandle = setTimeout(() => {
				cancel();
			}, timeoutMs);
		}
	}

	$: if (!show && wasOpen) {
		clearAutoCancel();
		wasOpen = false;
	}

	onDestroy(clearAutoCancel);

	const questionAllowsOther = (question: AskUserQuestion) => question.allow_other ?? allowOther;
	const chatDirection = (): 'auto' | 'ltr' | 'rtl' => {
		const direction = ($settings?.chatDirection ?? 'auto').toLowerCase();
		return direction === 'ltr' || direction === 'rtl' ? direction : 'auto';
	};

	$: question = questions[questionIndex];
	$: selectedAnswer = question ? answers[question.id] : undefined;
	$: selectedTextPlaceholder =
		question && selectedAnswer?.type === 'other' && selectedAnswer.option_index !== undefined
			? question.options[selectedAnswer.option_index]?.input_placeholder
			: undefined;

	const hasAnswers = (selected = answers) =>
		questions.length > 0 &&
		questions.every((question) => {
			const answer = selected[question.id];
			return answer?.type === 'option' || (answer?.type === 'other' && answer.text.trim() !== '');
		});

	$: complete = hasAnswers(answers);

	const submit = (selected = answers) => {
		if (!hasAnswers(selected)) {
			return;
		}

		const normalized: Record<string, DraftAnswer> = {};
		for (const question of questions) {
			const answer = selected[question.id];
			if (answer?.type === 'option') {
				normalized[question.id] = answer;
			} else if (answer?.type === 'other') {
				normalized[question.id] = {
					type: 'other',
					text: answer.text.trim()
				};
			}
		}

		show = false;
		dispatch('confirm', {
			status: 'answered',
			answers: normalized
		});
	};

	const advance = (selected = answers) => {
		if (questionIndex < questions.length - 1) {
			questionIndex += 1;
		} else if (hasAnswers(selected)) {
			submit(selected);
		}
	};

	const selectOption = async (question: AskUserQuestion, option: AskUserOption, index: number) => {
		const selection = optionSelection(option, index);
		const selected: Record<string, DraftAnswer> = {
			...answers,
			[question.id]: selection.answer
		};
		answers = selected;
		if (selection.focusTextInput) {
			await tick();
			otherAnswerInput?.focus();
		} else if (selection.advance) {
			advance(selected);
		}
	};

	const selectOther = (question: AskUserQuestion) => {
		const existing = answers[question.id];
		answers = {
			...answers,
			[question.id]: {
				type: 'other',
				text: existing?.type === 'other' ? existing.text : '',
				...(existing?.type === 'other' && existing.option_index !== undefined
					? { option_index: existing.option_index }
					: {})
			}
		};
	};

	const updateOther = (question: AskUserQuestion, text: string) => {
		answers = {
			...answers,
			[question.id]: {
				type: 'other',
				text,
				...(answers[question.id]?.type === 'other' && answers[question.id].option_index !== undefined
					? { option_index: answers[question.id].option_index }
					: {})
			}
		};
	};

	const isSelectedOption = (question: AskUserQuestion, index: number) => {
		const answer = answers[question.id];
		return (
			(answer?.type === 'option' || answer?.type === 'other') && answer.option_index === index
		);
	};

	const isSelectedOther = (question: AskUserQuestion) => answers[question.id]?.type === 'other';

	const otherText = (question: AskUserQuestion) => {
		const answer = answers[question.id];
		return answer?.type === 'other' ? answer.text : '';
	};
</script>

{#if show}
	<section
		dir={chatDirection()}
		class="my-1 rounded-2xl bg-gray-50/70 px-3.5 py-3 dark:bg-white/[0.035]"
	>
		<div class="space-y-2">
			{#if question}
				{#key question.id}
					<div class="space-y-2">
						<div>
							<div class="flex items-center justify-between gap-3">
								<div class="text-sm font-medium text-gray-900 dark:text-gray-100">
									{question.header}
								</div>
								{#if questions.length > 1}
									<div
										class="shrink-0 text-right text-[0.6875rem] text-gray-500 dark:text-gray-400"
									>
										{questionIndex + 1}/{questions.length}
									</div>
								{/if}
							</div>
							<div class="mt-0.5 text-xs leading-relaxed text-gray-600 dark:text-gray-300">
								{question.question}
							</div>
						</div>

						<div class="space-y-1">
							<div class="space-y-0.5">
								{#each question.options || [] as option, optionIndex}
									<button
										type="button"
										class="group flex w-full min-w-0 items-baseline gap-2 rounded-lg py-1.5 text-start transition-colors {isSelectedOption(
											question,
											optionIndex
										)
											? 'text-gray-950 dark:text-white'
											: 'text-gray-700 hover:text-gray-950 dark:text-gray-300 dark:hover:text-white'}"
										on:click={() => selectOption(question, option, optionIndex)}
									>
										<span class="min-w-0 shrink-0 text-xs">{option.label}</span>
										<Tooltip
											as="span"
											className="min-w-0 flex-1"
											content={option.description}
											placement="top-start"
										>
											<span
												class="block truncate text-xs leading-relaxed text-gray-500 transition-colors group-hover:text-gray-700 dark:text-gray-400 dark:group-hover:text-gray-300"
											>
												{option.description}
											</span>
										</Tooltip>
										{#if optionIndex === 0}
											<span
												class="shrink-0 rounded-full bg-gray-200/70 px-1.5 py-0.5 text-[0.625rem] text-gray-500 dark:bg-white/[0.08] dark:text-gray-400"
											>
												{$i18n.t('Recommended')}
											</span>
										{/if}
									</button>
								{/each}
							</div>

							{#if questionAllowsOther(question) || selectedTextPlaceholder}
								<div class="flex min-w-0 items-baseline gap-2 rounded-lg py-1.5">
									<div
										class="shrink-0 text-xs {isSelectedOther(question)
											? 'text-gray-950 dark:text-white'
											: 'text-gray-700 dark:text-gray-300'}"
									>
										{$i18n.t('Other')}
									</div>
									<input
										bind:this={otherAnswerInput}
										aria-label={selectedTextPlaceholder || $i18n.t('Other')}
										dir={chatDirection()}
										class="min-w-0 flex-1 bg-transparent text-xs text-gray-800 outline-hidden placeholder:text-gray-400 dark:text-gray-100 dark:placeholder:text-gray-500"
										placeholder={selectedTextPlaceholder || $i18n.t('Type your answer')}
										value={otherText(question)}
										on:focus={() => selectOther(question)}
										on:input={(event) =>
											updateOther(question, (event.currentTarget as HTMLInputElement).value)}
										on:keydown={(event) => {
											if (event.key === 'Enter') {
												event.preventDefault();
												advance();
											}
										}}
									/>
								</div>
							{/if}
						</div>
					</div>
				{/key}
			{/if}

			<div class="flex items-center justify-between gap-2">
				<div class="flex items-center gap-1.5">
					<button
						type="button"
						class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal transition disabled:opacity-60 text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-100"
						on:click={cancel}
					>
						{$i18n.t('Cancel')}
					</button>
					<button
						type="button"
						class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal transition disabled:opacity-60 text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-100"
						disabled={questionIndex === 0}
						on:click={() => (questionIndex -= 1)}
					>
						{$i18n.t('Previous')}
					</button>
				</div>
				{#if questionIndex < questions.length - 1}
					<button
						type="button"
						class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
						on:click={() => (questionIndex += 1)}
					>
						{$i18n.t('Next')}
					</button>
				{:else}
					<button
						type="button"
						class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white disabled:cursor-not-allowed"
						disabled={!complete}
						on:click={() => submit()}
					>
						{$i18n.t('Submit answers')}
					</button>
				{/if}
			</div>
		</div>
	</section>
{/if}

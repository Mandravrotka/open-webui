export const isPreparationAnalysisCurrent = (
	data: { analysis_current?: boolean } | null | undefined,
	localInputsDirty = false
): boolean => Boolean(data?.analysis_current) && !localInputsDirty;

export const preparationAnalysisWarnings = (
	data: Record<string, any> | null | undefined
): string[] => {
	const review = data?.source_review || {};
	const contradictions = (review.contradictions || []).map((item: any) =>
		typeof item === 'string' ? item : item?.text || `${item}`
	);
	const gaps = (review.gaps || []).map((item: any) => `${item}`);
	const unconfirmed = (data?.sources || [])
		.filter((source: any) => !source.confirmed)
		.map((source: any) => `Разбор файла «${source.name}» ещё не подтверждён.`);
	return [...contradictions, ...gaps, ...unconfirmed];
};

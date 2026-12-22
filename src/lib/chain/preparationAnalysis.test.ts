import { describe, expect, it } from 'vitest';

import { isPreparationAnalysisCurrent, preparationAnalysisWarnings } from './preparationAnalysis';

describe('preparation analysis gate', () => {
	it('allows discussion only after a successful analysis of current inputs', () => {
		expect(isPreparationAnalysisCurrent({ analysis_current: true })).toBe(true);
		expect(isPreparationAnalysisCurrent({ analysis_current: false })).toBe(false);
		expect(isPreparationAnalysisCurrent(undefined)).toBe(false);
	});

	it('locks discussion while local form edits are not yet saved and analyzed', () => {
		expect(isPreparationAnalysisCurrent({ analysis_current: true }, true)).toBe(false);
	});

	it('surfaces analysis findings and unconfirmed source parses before discussion', () => {
		expect(
			preparationAnalysisWarnings({
				source_review: {
					contradictions: [{ text: 'Материал расходится с документацией' }],
					gaps: ['Не указан допуск']
				},
				sources: [{ name: 'Деталь.stp', confirmed: false }]
			})
		).toEqual([
			'Материал расходится с документацией',
			'Не указан допуск',
			'Разбор файла «Деталь.stp» ещё не подтверждён.'
		]);
	});
});

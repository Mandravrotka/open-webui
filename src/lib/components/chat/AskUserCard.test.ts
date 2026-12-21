import { describe, expect, it } from 'vitest';

import { optionSelection } from './askUserCard';

describe('ask_user option selection', () => {
	it('keeps a text option in the card until the user enters text', () => {
		expect(
			optionSelection(
				{ label: 'Назову текстом', description: 'Введите материал', input_placeholder: 'Марка или класс материала' },
				1
			)
		).toEqual({
			answer: { type: 'other', text: '', option_index: 1 },
			advance: false,
			focusTextInput: true
		});
	});

	it('submits a regular option without opening the text field', () => {
		expect(optionSelection({ label: 'Оставить пробелом', description: 'Материал не указан' }, 0)).toEqual({
			answer: {
				type: 'option',
				option_index: 0,
				label: 'Оставить пробелом',
				description: 'Материал не указан'
			},
			advance: true,
			focusTextInput: false
		});
	});
});

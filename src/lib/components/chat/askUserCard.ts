export type AskUserOption = {
	label: string;
	description: string;
	input_placeholder?: string;
};

export type AskUserDraftAnswer =
	| {
			type: 'option';
			option_index: number;
			label: string;
			description: string;
	  }
	| {
			type: 'other';
			text: string;
			option_index?: number;
	  };

export const optionSelection = (option: AskUserOption, index: number) => {
	if (option.input_placeholder) {
		return {
			answer: { type: 'other', text: '', option_index: index } as AskUserDraftAnswer,
			advance: false,
			focusTextInput: true
		};
	}

	return {
		answer: {
			type: 'option',
			option_index: index,
			label: option.label,
			description: option.description
		} as AskUserDraftAnswer,
		advance: true,
		focusTextInput: false
	};
};

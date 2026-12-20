type AutoStartRequest = {
	id: string;
	prompt: string;
	empty: boolean;
	ready: boolean;
	submit: (prompt: string, options: { hidden: true }) => Promise<{ status: string }>;
};

/** Claim synchronously before submission; each chat gets its own attempt. */
export const createChatAutoStarter = () => {
	const attempted = new Set<string>();
	return async ({ id, prompt, empty, ready, submit }: AutoStartRequest) => {
		if (!id || !prompt || !empty || !ready || attempted.has(id)) return;
		attempted.add(id);
		try {
			const result = await submit(prompt, { hidden: true });
			if (result.status !== 'submitted') attempted.delete(id);
		} catch (error) {
			attempted.delete(id);
			throw error;
		}
	};
};

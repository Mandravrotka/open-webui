import { describe, expect, it, vi } from 'vitest';
import { createChatAutoStarter } from './auto-start';

describe('hidden chat auto-start', () => {
	const request = (id = 'c1') => ({
		id,
		prompt: 'Начни построение.',
		empty: true,
		ready: true,
		submit: vi.fn().mockResolvedValue({ status: 'submitted' })
	});

	it('starts hidden once per chat, including when navigating to the next chat', async () => {
		const start = createChatAutoStarter();
		const first = request();
		await Promise.all([start(first), start(first)]);
		await start(first);
		expect(first.submit).toHaveBeenCalledOnce();
		expect(first.submit).toHaveBeenCalledWith(first.prompt, { hidden: true });
		const next = request('c2');
		await start(next);
		expect(next.submit).toHaveBeenCalledOnce();
	});

	it('waits for socket/models and never resumes a nonempty chat on reload', async () => {
		const start = createChatAutoStarter();
		const current = request();
		await start({ ...current, ready: false });
		await start({ ...current, empty: false });
		expect(current.submit).not.toHaveBeenCalled();
		await start(current);
		expect(current.submit).toHaveBeenCalledOnce();
		await createChatAutoStarter()({ ...current, empty: false });
		expect(current.submit).toHaveBeenCalledOnce();
	});

	it('allows retry after a deferred or failed submission', async () => {
		const start = createChatAutoStarter();
		const current = request();
		current.submit.mockResolvedValueOnce({ status: 'deferred' });
		await start(current);
		current.submit.mockRejectedValueOnce(new Error('offline'));
		await expect(start(current)).rejects.toThrow('offline');
		await start(current);
		expect(current.submit).toHaveBeenCalledTimes(3);
	});
});

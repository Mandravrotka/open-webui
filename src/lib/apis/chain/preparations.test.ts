import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
	addChainPreparationSources,
	approveChainPreparation,
	chatChainPreparation,
	createChainPreparation,
	deleteChainPreparation,
	deleteChainPreparationSource,
	getChainPreparation,
	listChainPreparations,
	planChainPreparation,
	reviewChainPreparationSources,
	startChainPreparationDiscussion,
	updateChainPreparationForm,
	updateChainPreparationSource
} from './preparations';

const jsonResponse = (body: unknown, ok = true, status = 200) =>
	({
		ok,
		status,
		json: vi.fn().mockResolvedValue(body)
	}) as unknown as Response;

describe('chain preparations API client', () => {
	let fetchMock: ReturnType<typeof vi.fn>;

	beforeEach(() => {
		fetchMock = vi.fn();
		vi.stubGlobal('fetch', fetchMock);
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		vi.restoreAllMocks();
	});

	const lastCall = () => {
		const [url, init] = fetchMock.mock.calls.at(-1) as [string, RequestInit];
		return {
			url,
			method: init.method,
			headers: init.headers as Record<string, string>,
			body: init.body ? JSON.parse(String(init.body)) : undefined
		};
	};

	it('lists only saved drafts', async () => {
		fetchMock.mockResolvedValue(jsonResponse({ items: [{ id: 'p1' }], total: 1 }));
		const items = await listChainPreparations('token');
		expect(items).toEqual([{ id: 'p1' }]);
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/?status=draft',
			method: 'GET',
			headers: { authorization: 'Bearer token' }
		});
	});

	it('creates, loads and deletes a preparation draft', async () => {
		fetchMock.mockResolvedValue(jsonResponse({ id: 'p1', status: 'draft' }));
		await createChainPreparation('token', 'customer');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/',
			method: 'POST',
			body: { mode: 'customer' }
		});

		fetchMock.mockResolvedValue(jsonResponse({ id: 'p1' }));
		await getChainPreparation('token', 'p1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1',
			method: 'GET'
		});

		fetchMock.mockResolvedValue(jsonResponse({ ok: true }));
		await deleteChainPreparation('token', 'p1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1',
			method: 'DELETE'
		});
	});

	it('saves form, sources, review and source confirmation with expected bodies', async () => {
		fetchMock.mockResolvedValue(jsonResponse({ id: 'p1' }));
		await updateChainPreparationForm('token', 'p1', { goal: 'Цель' });
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/form',
			method: 'PATCH',
			body: { form: { goal: 'Цель' } }
		});

		await addChainPreparationSources('token', 'p1', ['f1', 'f2']);
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/sources',
			method: 'POST',
			body: { file_ids: ['f1', 'f2'] }
		});

		await reviewChainPreparationSources('token', 'p1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/sources/review',
			method: 'POST'
		});

		await updateChainPreparationSource('token', 'p1', 'f1', {
			confirmed: true,
			user_note: 'Уточнение'
		});
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/sources/f1',
			method: 'PATCH',
			body: { confirmed: true, user_note: 'Уточнение' }
		});

		await deleteChainPreparationSource('token', 'p1', 'f1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/sources/f1',
			method: 'DELETE'
		});
	});

	it('runs discussion, plan generation and approval through dedicated endpoints', async () => {
		fetchMock.mockResolvedValue(jsonResponse({ chat_id: 'c0', needs_initial_prompt: true }));
		await startChainPreparationDiscussion('token', 'p1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/discussion',
			method: 'POST'
		});

		fetchMock.mockResolvedValue(jsonResponse({ id: 'p1' }));
		await chatChainPreparation('token', 'p1', 'Вопрос');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/chat',
			method: 'POST',
			body: { message: 'Вопрос' }
		});

		await planChainPreparation('token', 'p1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/plan',
			method: 'POST'
		});

		fetchMock.mockResolvedValue(jsonResponse({ chat_id: 'c1', preparation: { id: 'p1' } }));
		const approved = await approveChainPreparation('token', 'p1');
		expect(approved.chat_id).toBe('c1');
		expect(lastCall()).toMatchObject({
			url: '/api/v1/chain/preparations/p1/approve',
			method: 'POST'
		});
	});

	it('surfaces validation errors from the backend', async () => {
		fetchMock.mockResolvedValue(
			jsonResponse({ detail: [{ msg: 'Поле обязательно' }, { msg: 'Нужен файл' }] }, false, 400)
		);
		await expect(updateChainPreparationForm('token', 'p1', {})).rejects.toThrow(
			'Поле обязательно, Нужен файл'
		);
		fetchMock.mockResolvedValue(jsonResponse({ detail: 'Сверка не выполнена' }, false, 400));
		await expect(planChainPreparation('token', 'p1')).rejects.toThrow('Сверка не выполнена');
	});
});

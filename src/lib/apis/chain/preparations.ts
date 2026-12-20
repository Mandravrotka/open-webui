import { WEBUI_API_BASE_URL } from '$lib/constants';

export type ChainPreparation = {
	id: string;
	user_id: string;
	mode: string;
	status: string;
	data: Record<string, any>;
	created_at: number;
	updated_at: number;
};

const errorDetail = (err: any) => {
	if (Array.isArray(err?.detail)) {
		return err.detail.map((item: any) => item?.msg || JSON.stringify(item)).join(', ');
	}
	return err?.detail ?? err?.message ?? String(err);
};

const request = async (
	token: string,
	path: string,
	options: RequestInit = {}
): Promise<any> => {
	let error = null;
	const res = await fetch(`${WEBUI_API_BASE_URL}/chain/preparations${path}`, {
		...options,
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` }),
			...(options.headers || {})
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			if (res.status === 204) return null;
			return res.json();
		})
		.catch((err) => {
			error = errorDetail(err);
			console.error(err);
			return null;
		});

	if (error) throw new Error(error);
	return res;
};

export const listChainPreparations = (token: string) =>
	request(token, '/?status=draft', { method: 'GET' }).then((res) => res?.items ?? []);

export const createChainPreparation = (token: string, mode: string) =>
	request(token, '/', {
		method: 'POST',
		body: JSON.stringify({ mode })
	});

export const getChainPreparation = (token: string, id: string) =>
	request(token, `/${id}`, { method: 'GET' });

export const deleteChainPreparation = (token: string, id: string) =>
	request(token, `/${id}`, { method: 'DELETE' });

export const updateChainPreparationForm = (token: string, id: string, form: Record<string, any>) =>
	request(token, `/${id}/form`, {
		method: 'PATCH',
		body: JSON.stringify({ form })
	});

export const addChainPreparationSources = (token: string, id: string, fileIds: string[]) =>
	request(token, `/${id}/sources`, {
		method: 'POST',
		body: JSON.stringify({ file_ids: fileIds })
	});

export const reviewChainPreparationSources = (token: string, id: string) =>
	request(token, `/${id}/sources/review`, { method: 'POST' });

export const updateChainPreparationSource = (
	token: string,
	id: string,
	fileId: string,
	payload: { confirmed?: boolean; user_note?: string }
) =>
	request(token, `/${id}/sources/${fileId}`, {
		method: 'PATCH',
		body: JSON.stringify(payload)
	});

export const deleteChainPreparationSource = (token: string, id: string, fileId: string) =>
	request(token, `/${id}/sources/${fileId}`, { method: 'DELETE' });

export const startChainPreparationDiscussion = (token: string, id: string) =>
	request(token, `/${id}/discussion`, { method: 'POST' });

export const chatChainPreparation = (token: string, id: string, message: string) =>
	request(token, `/${id}/chat`, {
		method: 'POST',
		body: JSON.stringify({ message })
	});

export const planChainPreparation = (token: string, id: string) =>
	request(token, `/${id}/plan`, { method: 'POST' });

export const approveChainPreparation = (token: string, id: string) =>
	request(token, `/${id}/approve`, { method: 'POST' });

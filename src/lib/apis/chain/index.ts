import { WEBUI_API_BASE_URL } from '$lib/constants';

const getErrorDetail = (err: any) => {
	if (Array.isArray(err?.detail)) {
		return err.detail.map((e: { msg?: string }) => e.msg || JSON.stringify(e)).join(', ');
	}

	return err?.detail ?? err;
};

export const getChatChain = async (token: string, chatId: string, signal?: AbortSignal) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/chats/${chatId}/chain`, {
		signal,
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			// 304 — данных нет, панель оставляет прошлый снимок.
			if (res.status === 304) return null;
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			if (signal?.aborted) return null;
			error = getErrorDetail(err);
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

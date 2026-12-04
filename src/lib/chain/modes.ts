/**
 * Режимы построения кооперационной цепочки.
 *
 * Режим — это начальные данные чата, а не второй промпт в коде: промпт,
 * инструменты, скиллы и базы знаний приходят из настроек инстанса. Здесь
 * лежит только то, что отличается от режима к режиму: модель и метка в
 * `chat.meta.chain_mode`.
 */

export type ChainModeId = 'customer' | 'state' | 'small-production';

export type ChainMode = {
	id: ChainModeId;
	labelKey: string;
	descriptionKey: string;
	available: boolean;
	model?: string;
};

/** Модель для прогонов и тестов: платную не подключаем. */
export const CHAIN_MODEL = 'nvidia/nemotron-3.5-super-vl:free';

export const DEFAULT_CHAIN_MODE: ChainModeId = 'customer';

export const CHAIN_MODES: ChainMode[] = [
	{
		id: 'customer',
		labelKey: 'Third-party customer',
		descriptionKey:
			'Orders a finished product and selects contractors for production and transport.',
		available: true,
		model: CHAIN_MODEL
	},
	{
		id: 'state',
		labelKey: 'Government',
		descriptionKey: 'State order with its own supplier and reporting rules.',
		available: false
	},
	{
		id: 'small-production',
		labelKey: 'Small production',
		descriptionKey: 'In-house production backed by local suppliers.',
		available: false
	}
];

export const chainModeMeta = (mode: ChainModeId) => ({ chain_mode: mode });

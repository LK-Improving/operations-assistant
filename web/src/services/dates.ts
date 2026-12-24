const SHANGHAI_OFFSET_MS = 8 * 60 * 60 * 1000;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export interface QuickDatePreset {
  label: string;
  offsetDays: number;
}

export const QUICK_DATE_PRESETS: ReadonlyArray<QuickDatePreset> = [
  { label: '昨天', offsetDays: -1 },
  { label: '今天', offsetDays: 0 },
  { label: '前天', offsetDays: -2 },
];

function formatUtcIsoDate(date: Date): string {
  const year = date.getUTCFullYear();
  const month = String(date.getUTCMonth() + 1).padStart(2, '0');
  const day = String(date.getUTCDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

export function isIsoDate(value: string): boolean {
  if (!ISO_DATE_RE.test(value)) return false;
  const [year, month, day] = value.split('-').map(Number);
  const parsed = new Date(Date.UTC(year, month - 1, day));
  return (
    parsed.getUTCFullYear() === year &&
    parsed.getUTCMonth() === month - 1 &&
    parsed.getUTCDate() === day
  );
}

/**
 * 统一按 Asia/Shanghai（UTC+8）计算自然日 YYYY-MM-DD，与服务端 shanghai_today() 保持一致。
 */
export function getShanghaiDateString(offsetDays = 0, now: Date = new Date()): string {
  const shanghaiNow = new Date(now.getTime() + SHANGHAI_OFFSET_MS);
  const shifted = new Date(
    Date.UTC(
      shanghaiNow.getUTCFullYear(),
      shanghaiNow.getUTCMonth(),
      shanghaiNow.getUTCDate() + offsetDays,
    ),
  );
  return formatUtcIsoDate(shifted);
}

export function shiftIsoDate(isoDate: string, offsetDays: number): string {
  const [year, month, day] = isoDate.split('-').map(Number);
  const shifted = new Date(Date.UTC(year, month - 1, day + offsetDays));
  return formatUtcIsoDate(shifted);
}

export function resolveQuickDateValue(preset: QuickDatePreset, todayIso: string): string {
  return shiftIsoDate(todayIso, preset.offsetDays);
}

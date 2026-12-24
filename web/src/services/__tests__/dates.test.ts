import { describe, expect, it } from 'vitest';
import {
  QUICK_DATE_PRESETS,
  getShanghaiDateString,
  isIsoDate,
  resolveQuickDateValue,
  shiftIsoDate,
} from '@/services/dates';

describe('dates utilities (Asia/Shanghai)', () => {
  it('computes Shanghai calendar dates across UTC midnight boundaries', () => {
    // 2026-12-21T16:30:00Z is 2026-12-22 00:30 in Asia/Shanghai
    const now = new Date('2026-12-21T16:30:00Z');
    expect(getShanghaiDateString(0, now)).toBe('2026-12-22');
    expect(getShanghaiDateString(-1, now)).toBe('2026-12-21');
    expect(getShanghaiDateString(-2, now)).toBe('2026-12-20');
  });

  it('keeps UTC and Shanghai same day before midnight rollover', () => {
    // 2026-12-21T15:59:59Z is 2026-12-21 23:59:59 in Asia/Shanghai
    const now = new Date('2026-12-21T15:59:59Z');
    expect(getShanghaiDateString(0, now)).toBe('2026-12-21');
    expect(getShanghaiDateString(-1, now)).toBe('2026-12-20');
  });

  it('handles month and year boundaries when shifting ISO dates', () => {
    expect(shiftIsoDate('2026-01-01', -1)).toBe('2025-12-31');
    expect(shiftIsoDate('2026-01-01', -2)).toBe('2025-12-30');
    expect(shiftIsoDate('2024-03-01', -1)).toBe('2024-02-29');
  });

  it('validates ISO calendar dates strictly', () => {
    expect(isIsoDate('2026-12-21')).toBe(true);
    expect(isIsoDate('2026-02-30')).toBe(false);
    expect(isIsoDate('昨天')).toBe(false);
    expect(isIsoDate('')).toBe(false);
  });

  it('maps quick date presets symmetrically with ISO date strings', () => {
    const todayIso = '2026-12-22';
    const mapped = Object.fromEntries(
      QUICK_DATE_PRESETS.map((preset) => [preset.label, resolveQuickDateValue(preset, todayIso)]),
    );
    expect(mapped).toEqual({
      昨天: '2026-12-21',
      今天: '2026-12-22',
      前天: '2026-12-20',
    });
  });
});

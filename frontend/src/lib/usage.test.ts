import { describe, expect, it } from 'vitest';
import { formatAgo, formatReset, windowLabel } from './usage';

describe('UsagePanel helpers', () => {
  it('labels known windows in Korean', () => {
    expect(windowLabel('five_hour')).toBe('5시간 한도');
    expect(windowLabel('seven_day')).toBe('주간 한도');
    expect(windowLabel('something_new')).toBe('something_new');
  });

  it('shows today as a time and other days with a date', () => {
    const now = new Date(2026, 11, 9, 10, 0);
    const today = new Date(2026, 11, 9, 13, 30).getTime() / 1000;
    expect(formatReset(today, now)).toMatch(/^오늘 13:30$/);
    const later = new Date(2026, 11, 15, 9, 0).getTime() / 1000;
    expect(formatReset(later, now)).toContain('15');
    expect(formatReset(later, now)).toContain('09:00');
  });

  it('formats how long ago', () => {
    const now = Date.UTC(2026, 11, 9, 10, 0);
    expect(formatAgo(now / 1000, now)).toBe('방금');
    expect(formatAgo(now / 1000 - 5 * 60, now)).toBe('5분 전');
    expect(formatAgo(now / 1000 - 3 * 3600, now)).toBe('3시간 전');
  });
});

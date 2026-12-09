import { describe, expect, it } from 'vitest';
import { formatAgo, formatReset, googleBannerText, usageLevel, windowElapsed, windowLabel } from './usage';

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

describe('googleBannerText', () => {
  const base = { connected: true, reauth_path: '/v1/connectors/gcalendar/oauth/start' };
  it('is silent when fine or not connected', () => {
    expect(googleBannerText({ ...base, state: 'ok' })).toBeNull();
    expect(googleBannerText({ ...base, connected: false, state: 'not_connected' })).toBeNull();
    expect(googleBannerText(undefined)).toBeNull();
  });
  it('warns before and after expiry', () => {
    const now = new Date(2026, 11, 15, 9, 0);
    const exp = new Date(2026, 11, 15, 15, 41).getTime() / 1000;
    expect(googleBannerText({ ...base, state: 'expiring', expires_at: exp }, now)).toContain('오늘 15:41');
    expect(googleBannerText({ ...base, state: 'expired' })).toContain('만료됐어요');
  });
});

describe('usageLevel / windowElapsed', () => {
  it('labels levels', () => {
    expect(usageLevel(0.15).tone).toBe('ok');
    expect(usageLevel(0.7)).toEqual({ label: '주의', tone: 'warning' });
    expect(usageLevel(0.95).label).toBe('한도 임박');
  });
  it('computes elapsed share of a window', () => {
    const now = 1_000_000_000_000;
    expect(windowElapsed('five_hour', now / 1000 + 2.5 * 3600, now)).toBeCloseTo(0.5);
    expect(windowElapsed('seven_day', now / 1000 + 7 * 86400, now)).toBe(0);
    expect(windowElapsed('unknown', now / 1000, now)).toBeNull();
    expect(windowElapsed('five_hour', null, now)).toBeNull();
  });
});

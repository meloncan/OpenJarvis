// [custom] Pure helpers for the usage panel (kept out of the component so tests
// do not need the store).

const WINDOW_LABELS: Record<string, string> = {
  five_hour: '5시간 한도',
  seven_day: '주간 한도',
  seven_day_opus: '주간 한도 (Opus)',
  seven_day_sonnet: '주간 한도 (Sonnet)',
};

export function windowLabel(name: string): string {
  return WINDOW_LABELS[name] ?? name;
}

/** Reset time in the user's locale: "13:30" today, otherwise "12/15 (화) 09:00". */
export function formatReset(unixSeconds: number, now: Date = new Date()): string {
  const d = new Date(unixSeconds * 1000);
  const time = d.toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit', hour12: false });
  if (d.toDateString() === now.toDateString()) return `오늘 ${time}`;
  const day = d.toLocaleDateString('ko-KR', { month: 'numeric', day: 'numeric', weekday: 'short' });
  return `${day} ${time}`;
}

export function formatAgo(unixSeconds: number, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - unixSeconds * 1000) / 60000));
  if (minutes < 1) return '방금';
  if (minutes < 60) return `${minutes}분 전`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}시간 전`;
  return `${Math.round(hours / 24)}일 전`;
}

export interface GoogleStatus {
  connected: boolean;
  state: 'ok' | 'expiring' | 'expired' | 'not_connected';
  expires_at?: number | null;
  reauth_path: string;
}

/** Banner text for the chat screen, or null when no warning is needed. */
export function googleBannerText(g: GoogleStatus | undefined, now: Date = new Date()): string | null {
  if (!g || !g.connected) return null;
  if (g.state === 'expired') return '구글 캘린더 연결이 만료됐어요. 다시 연결해야 일정을 볼 수 있어요.';
  if (g.state === 'expiring') {
    const when = g.expires_at ? formatReset(g.expires_at, now) : '곧';
    return `구글 캘린더 연결이 ${when}에 만료돼요. 미리 다시 연결해 주세요.`;
  }
  return null;
}

export type UsageLevel = { label: string; tone: 'ok' | 'warning' | 'critical' };

/** Status for a used fraction: color is never alone, the label goes with it. */
export function usageLevel(fraction: number): UsageLevel {
  if (fraction >= 0.9) return { label: '한도 임박', tone: 'critical' };
  if (fraction >= 0.7) return { label: '주의', tone: 'warning' };
  return { label: '여유', tone: 'ok' };
}

const WINDOW_SECONDS: Record<string, number> = {
  five_hour: 5 * 3600,
  seven_day: 7 * 24 * 3600,
  seven_day_opus: 7 * 24 * 3600,
  seven_day_sonnet: 7 * 24 * 3600,
};

/** Share of the window's time already gone (0–1), or null if unknown. */
export function windowElapsed(name: string, resetsAt: number | null | undefined, nowMs: number = Date.now()): number | null {
  const length = WINDOW_SECONDS[name];
  if (!length || !resetsAt) return null;
  const left = resetsAt - nowMs / 1000;
  return Math.min(1, Math.max(0, 1 - left / length));
}

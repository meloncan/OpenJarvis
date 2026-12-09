// [custom] Right-hand panel: Claude subscription usage + ElevenLabs credits.
// Replaces the upstream SystemPanel (energy, cloud price comparison) in ChatPage;
// SystemPanel itself is left untouched for upstream merges.
import { useCallback, useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { useAppStore } from '../../lib/store';
import { getBase, authHeaders } from '../../lib/api';
import {
  formatAgo,
  formatReset,
  usageLevel,
  windowElapsed,
  windowLabel,
  type GoogleStatus,
} from '../../lib/usage';

interface ClaudeWindow {
  name: string;
  utilization: number;
  resets_at?: number | null;
  status?: string | null;
}

interface UsageData {
  claude: { available: boolean; reason?: string; seen_at?: number; windows?: ClaudeWindow[] };
  elevenlabs: {
    available: boolean;
    reason?: string;
    used?: number;
    limit?: number;
    remaining?: number;
    resets_at?: number | null;
    tier?: string;
  };
  google?: GoogleStatus;
}

const ELEVEN_REASONS: Record<string, string> = {
  no_key: 'ElevenLabs 키가 설정되지 않았습니다',
  permission: '키에 User: Read 권한이 필요합니다',
  unauthorized: '키가 거부되었습니다',
};

const TONE_COLOR = {
  ok: 'var(--color-accent)',
  warning: '#d97706',
  critical: 'var(--color-error, #dc2626)',
} as const;

/**
 * Meter: one ratio against its limit. 10px track, a 2px time-elapsed tick
 * when known (left of the tick = on pace), big figure + status label.
 */
function Meter({
  label,
  fraction,
  elapsed,
  figure,
  detail,
}: {
  label: string;
  fraction: number;
  elapsed?: number | null;
  figure: string;
  detail?: string;
}) {
  const pct = Math.min(100, Math.max(0, fraction * 100));
  const level = usageLevel(fraction);
  const color = TONE_COLOR[level.tone];
  const tip = [`${label} ${Math.round(pct)}% 사용`, elapsed != null ? `시간 경과 ${Math.round(elapsed * 100)}%` : '', detail ?? '']
    .filter(Boolean)
    .join(' · ');
  return (
    <div title={tip}>
      <div className="flex items-end justify-between mb-1.5">
        <div className="flex flex-col">
          <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{label}</span>
          <span className="text-[11px] flex items-center gap-1" style={{ color: 'var(--color-text-tertiary)' }}>
            <span className="inline-block w-1.5 h-1.5 rounded-full" style={{ background: color }} aria-hidden />
            {level.label}
          </span>
        </div>
        <span className="text-2xl font-semibold tabular-nums leading-none" style={{ color: 'var(--color-text)' }}>
          {figure}
        </span>
      </div>
      <div
        className="relative h-2.5 w-full rounded-full"
        style={{ background: 'var(--color-bg-tertiary)' }}
        role="meter"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(pct)}
        aria-label={label}
      >
        <div className="h-full rounded-full transition-all" style={{ width: `${pct}%`, minWidth: pct > 0 ? 4 : 0, background: color }} />
        {elapsed != null && (
          <div
            className="absolute -top-1 -bottom-1 w-0.5 rounded-full"
            style={{ left: `calc(${elapsed * 100}% - 1px)`, background: 'var(--color-text-secondary)' }}
            aria-hidden
          />
        )}
      </div>
    </div>
  );
}

function Heading({ children }: { children: React.ReactNode }) {
  return (
    <h4 className="text-[11px] font-medium uppercase tracking-wide mb-2" style={{ color: 'var(--color-text-tertiary)' }}>
      {children}
    </h4>
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="text-[11px] mt-2" style={{ color: 'var(--color-text-tertiary)' }}>{children}</p>;
}

export function UsagePanel() {
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const isStreaming = useAppStore((s) => s.streamState.isStreaming);
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [failed, setFailed] = useState(false);

  const fetchUsage = useCallback(async () => {
    try {
      const res = await fetch(`${getBase()}/v1/usage`, { headers: authHeaders() });
      if (!res.ok) throw new Error(String(res.status));
      setUsage((await res.json()) as UsageData);
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, []);

  useEffect(() => {
    void fetchUsage();
    const interval = setInterval(fetchUsage, 30000);
    return () => clearInterval(interval);
  }, [fetchUsage]);

  // A finished reply carries fresh Claude limits.
  useEffect(() => {
    if (!isStreaming) void fetchUsage();
  }, [isStreaming, fetchUsage]);

  const claude = usage?.claude;
  const eleven = usage?.elevenlabs;

  return (
    <div
      className="flex flex-col h-full overflow-y-auto"
      style={{ width: 280, minWidth: 280, background: 'var(--color-bg)', borderLeft: '1px solid var(--color-border)' }}
    >
      <div className="flex items-center justify-between px-4 py-3 shrink-0" style={{ borderBottom: '1px solid var(--color-border)' }}>
        <span className="text-xs font-semibold tracking-wide uppercase" style={{ color: 'var(--color-text-secondary)' }}>
          사용량
        </span>
        <button
          onClick={toggleSystemPanel}
          className="p-1 rounded-md transition-colors cursor-pointer"
          style={{ color: 'var(--color-text-tertiary)' }}
          title="Close panel"
        >
          <X size={14} />
        </button>
      </div>

      <div className="flex flex-col gap-6 p-4">
        {failed && !usage && <Note>서버에서 사용량을 가져오지 못했습니다.</Note>}

        <section>
          <Heading>Claude 구독</Heading>
          {claude?.available && claude.windows?.length ? (
            <div className="flex flex-col gap-3">
              {claude.windows.map((w) => (
                <div key={w.name}>
                  <Meter
                    label={windowLabel(w.name)}
                    fraction={w.utilization}
                    elapsed={windowElapsed(w.name, w.resets_at)}
                    figure={`${Math.round(w.utilization * 100)}%`}
                    detail={w.resets_at ? `초기화 ${formatReset(w.resets_at)}` : undefined}
                  />
                  {w.resets_at ? <Note>초기화 {formatReset(w.resets_at)}</Note> : null}
                </div>
              ))}
              <Note>
                <span className="inline-block w-0.5 h-2.5 align-middle mr-1" style={{ background: 'var(--color-text-secondary)' }} aria-hidden />
                세로선은 한도 기간 중 지난 시간이에요. 막대가 선보다 짧으면 여유 있게 쓰는 중이에요.
              </Note>
              {claude.seen_at ? <Note>마지막 답변 기준 · {formatAgo(claude.seen_at)}</Note> : null}
            </div>
          ) : (
            usage && <Note>아직 기록이 없습니다. Claude와 한 번 대화하면 표시됩니다.</Note>
          )}
        </section>

        {usage?.google?.connected && (
          <section>
            <Heading>구글 캘린더 연결</Heading>
            <div className="flex items-baseline justify-between">
              <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                {usage.google.state === 'expired' ? '만료됨' : usage.google.expires_at ? `만료 ${formatReset(usage.google.expires_at)}` : '연결됨'}
              </span>
              <a
                href={`${getBase()}${usage.google.reauth_path}`}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs"
                style={{ color: 'var(--color-accent)' }}
              >
                다시 연결
              </a>
            </div>
            <Note>테스트 모드라 7일마다 다시 연결해야 해요</Note>
          </section>
        )}

        <section>
          <Heading>ElevenLabs 크레딧</Heading>
          {eleven?.available && eleven.limit ? (
            <div>
              <Meter
                label="이번 달 사용"
                fraction={(eleven.used ?? 0) / eleven.limit}
                figure={`${Math.round(((eleven.used ?? 0) / eleven.limit) * 100)}%`}
              />
              <div className="grid grid-cols-2 gap-2 mt-3">
                <div className="rounded-lg px-3 py-2" style={{ background: 'var(--color-bg-secondary)' }}>
                  <div className="text-[11px] flex items-center gap-1" style={{ color: 'var(--color-text-tertiary)' }}>
                    <span className="inline-block w-2 h-2 rounded-sm" style={{ background: TONE_COLOR[usageLevel((eleven.used ?? 0) / eleven.limit).tone] }} aria-hidden />
                    사용
                  </div>
                  <div className="text-base font-semibold tabular-nums" style={{ color: 'var(--color-text)' }}>
                    {(eleven.used ?? 0).toLocaleString()}
                  </div>
                </div>
                <div className="rounded-lg px-3 py-2" style={{ background: 'var(--color-bg-secondary)' }}>
                  <div className="text-[11px] flex items-center gap-1" style={{ color: 'var(--color-text-tertiary)' }}>
                    <span className="inline-block w-2 h-2 rounded-sm" style={{ background: 'var(--color-bg-tertiary)', border: '1px solid var(--color-border)' }} aria-hidden />
                    남음
                  </div>
                  <div className="text-base font-semibold tabular-nums" style={{ color: 'var(--color-text)' }}>
                    {(eleven.remaining ?? 0).toLocaleString()}
                  </div>
                </div>
              </div>
              <Note>한도 {eleven.limit.toLocaleString()} 크레딧 · flash 기준 약 {((eleven.remaining ?? 0) * 2).toLocaleString()}자 더 읽을 수 있어요</Note>
              {eleven.resets_at ? <Note>충전 {formatReset(eleven.resets_at)}</Note> : null}
            </div>
          ) : (
            eleven && <Note>{ELEVEN_REASONS[eleven.reason ?? ''] ?? `불러오지 못했습니다 (${eleven.reason})`}</Note>
          )}
        </section>
      </div>
    </div>
  );
}

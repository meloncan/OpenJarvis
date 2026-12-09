// [custom] Right-hand panel: Claude subscription usage + ElevenLabs credits.
// Replaces the upstream SystemPanel (energy, cloud price comparison) in ChatPage;
// SystemPanel itself is left untouched for upstream merges.
import { useCallback, useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { useAppStore } from '../../lib/store';
import { getBase, authHeaders } from '../../lib/api';
import { formatAgo, formatReset, windowLabel, type GoogleStatus } from '../../lib/usage';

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

function Bar({ fraction }: { fraction: number }) {
  const pct = Math.min(100, Math.max(0, fraction * 100));
  const color = pct >= 90 ? 'var(--color-error, #dc2626)' : pct >= 70 ? '#d97706' : 'var(--color-accent)';
  return (
    <div className="h-1.5 w-full rounded-full overflow-hidden" style={{ background: 'var(--color-bg-tertiary)' }}>
      <div className="h-full rounded-full transition-all" style={{ width: `${pct}%`, background: color }} />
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
                  <div className="flex items-baseline justify-between mb-1">
                    <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{windowLabel(w.name)}</span>
                    <span className="text-sm font-semibold tabular-nums" style={{ color: 'var(--color-text)' }}>
                      {Math.round(w.utilization * 100)}%
                    </span>
                  </div>
                  <Bar fraction={w.utilization} />
                  {w.resets_at ? <Note>초기화 {formatReset(w.resets_at)}</Note> : null}
                </div>
              ))}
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
              <div className="flex items-baseline justify-between mb-1">
                <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>남은 크레딧</span>
                <span className="text-sm font-semibold tabular-nums" style={{ color: 'var(--color-text)' }}>
                  {(eleven.remaining ?? 0).toLocaleString()} / {eleven.limit.toLocaleString()}
                </span>
              </div>
              <Bar fraction={(eleven.used ?? 0) / eleven.limit} />
              <Note>flash 기준 약 {((eleven.remaining ?? 0) * 2).toLocaleString()}자 더 읽을 수 있어요</Note>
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

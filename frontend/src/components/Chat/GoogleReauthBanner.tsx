// [custom] Warns a day before the Google Calendar consent (Testing mode, 7 days)
// runs out, and when the refresh token has actually been rejected.
import { useCallback, useEffect, useState } from 'react';
import { CalendarClock, X } from 'lucide-react';
import { getBase, authHeaders } from '../../lib/api';
import { googleBannerText, type GoogleStatus } from '../../lib/usage';

const POLL_MS = 10 * 60 * 1000;

export function GoogleReauthBanner() {
  const [status, setStatus] = useState<GoogleStatus | undefined>();
  const [dismissed, setDismissed] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await fetch(`${getBase()}/v1/usage`, { headers: authHeaders() });
      if (res.ok) setStatus(((await res.json()) as { google?: GoogleStatus }).google);
    } catch {
      // best-effort
    }
  }, []);

  useEffect(() => {
    void load();
    const interval = setInterval(load, POLL_MS);
    const onVisible = () => { if (document.visibilityState === 'visible') void load(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => { clearInterval(interval); document.removeEventListener('visibilitychange', onVisible); };
  }, [load]);

  const text = googleBannerText(status);
  if (!text || !status || (dismissed && status.state !== 'expired')) return null;

  return (
    <div
      className="mx-4 mb-2 flex items-center gap-3 px-4 py-3 rounded-lg text-sm shrink-0"
      style={{ background: 'var(--color-accent-subtle)', border: '1px solid var(--color-border)' }}
    >
      <CalendarClock size={16} style={{ color: 'var(--color-accent)', flexShrink: 0 }} />
      <span style={{ color: 'var(--color-text-secondary)', flex: 1 }}>{text}</span>
      <a
        href={`${getBase()}${status.reauth_path}`}
        target="_blank"
        rel="noopener noreferrer"
        className="px-3 py-1 rounded text-xs font-medium"
        style={{ background: 'var(--color-accent)', color: 'var(--color-on-accent)', textDecoration: 'none' }}
      >
        다시 연결
      </a>
      {status.state !== 'expired' && (
        <button
          onClick={() => setDismissed(true)}
          className="p-1 rounded cursor-pointer"
          style={{ color: 'var(--color-text-tertiary)', background: 'transparent', border: 'none' }}
          title="닫기"
        >
          <X size={14} />
        </button>
      )}
    </div>
  );
}

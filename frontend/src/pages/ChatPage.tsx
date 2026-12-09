import { ChatArea } from '../components/Chat/ChatArea';
// [custom] usage panel (Claude subscription + ElevenLabs credits) instead of SystemPanel
import { UsagePanel } from '../components/Chat/UsagePanel';
import { useAppStore } from '../lib/store';

export function ChatPage() {
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);

  return (
    <div className="flex h-full overflow-hidden">
      <div className="flex-1 min-w-0">
        <ChatArea />
      </div>
      {systemPanelOpen && <UsagePanel />}
    </div>
  );
}

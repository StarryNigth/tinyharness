import { useCallback, useState } from 'react';
import { useApp } from '../store';
import TopBar from './TopBar';
import Sidebar from './Sidebar';
import ChatView from './ChatView';
import Composer from './Composer';
import RightPanel from './RightPanel';

const SIDEBAR_MIN = 200;
const SIDEBAR_MAX = 420;
const RIGHT_MIN = 220;
const RIGHT_MAX = 420;

export default function Workspace() {
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [sidebarWidth, setSidebarWidth] = useState(240);
  const [rightWidth, setRightWidth] = useState(260);
  const statusMessage = useApp((s) => s.statusMessage);
  const settings = useApp((s) => s.settings);
  const missingKey = Boolean(settings && !settings.has_api_key);

  const startResize = useCallback(
    (side: 'left' | 'right', event: React.MouseEvent) => {
      event.preventDefault();
      const startX = event.clientX;
      const startWidth = side === 'left' ? sidebarWidth : rightWidth;
      const move = (ev: MouseEvent) => {
        const delta = ev.clientX - startX;
        if (side === 'left') {
          setSidebarWidth(Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, startWidth + delta)));
        } else {
          setRightWidth(Math.min(RIGHT_MAX, Math.max(RIGHT_MIN, startWidth - delta)));
        }
      };
      const up = () => {
        window.removeEventListener('mousemove', move);
        window.removeEventListener('mouseup', up);
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
      };
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
      window.addEventListener('mousemove', move);
      window.addEventListener('mouseup', up);
    },
    [sidebarWidth, rightWidth],
  );

  return (
    <div className="flex h-full flex-col" style={{ background: 'var(--bg)', color: 'var(--text)' }}>
      <TopBar sidebarOpen={sidebarOpen} onToggleSidebar={() => setSidebarOpen((v) => !v)} />
      <div className="flex min-h-0 flex-1">
        {sidebarOpen && (
          <>
            <div
              className="min-h-0 shrink-0 border-r"
              style={{ width: sidebarWidth, borderColor: 'var(--border)', background: 'var(--sidebar-bg)' }}
            >
              <Sidebar />
            </div>
            <div
              className="w-[4px] shrink-0 cursor-col-resize transition-colors hover:bg-[var(--border)]"
              onMouseDown={(event) => startResize('left', event)}
            />
          </>
        )}
        <main className="flex min-w-0 flex-1 flex-col">
          {missingKey && (
            <div
              className="shrink-0 border-b px-4 py-2 text-xs"
              style={{ background: 'var(--warn-bg)', borderColor: 'var(--warn-border)', color: 'var(--warn-text)' }}
            >
              未配置 API Key：请点击左下角设置（齿轮）填写后再发送消息
            </div>
          )}
          <ChatView />
          <Composer />
        </main>
        <div
          className="w-[4px] shrink-0 cursor-col-resize transition-colors hover:bg-[var(--border)]"
          onMouseDown={(event) => startResize('right', event)}
        />
        <aside
          className="min-h-0 shrink-0 border-l"
          style={{ width: rightWidth, borderColor: 'var(--border)', background: 'var(--bg)' }}
        >
          <RightPanel />
        </aside>
      </div>
      <div
        className="flex h-6 shrink-0 items-center gap-2 border-t px-3 text-[11px]"
        style={{ borderColor: 'var(--border)', color: 'var(--muted)', background: 'var(--sidebar-bg)' }}
      >
        <span className="truncate">{statusMessage}</span>
      </div>
    </div>
  );
}

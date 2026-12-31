import { useEffect, useState } from 'react';
import { useApp } from '../store';
import { ChevronIcon, FolderIcon, GearIcon, PlusIcon } from './Icons';

interface MenuState {
  x: number;
  y: number;
  sessionId: string;
  workspace: string;
}

export function basename(fullPath: string): string {
  if (!fullPath) return '';
  const parts = fullPath.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || fullPath;
}

export default function Sidebar() {
  const workspace = useApp((s) => s.workspace);
  const session = useApp((s) => s.session);
  const workspaceSessions = useApp((s) => s.workspaceSessions);
  const running = useApp((s) => Boolean((s.live && s.live.running) || s.modelStatus?.running));
  const {
    chooseWorkspace,
    newSession,
    newSessionInWorkspace,
    openSessionInWorkspace,
    confirmDeleteSession,
    confirmClearSession,
    openSettings,
  } = useApp.getState();
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    window.addEventListener('mousedown', close);
    window.addEventListener('blur', close);
    return () => {
      window.removeEventListener('mousedown', close);
      window.removeEventListener('blur', close);
    };
  }, [menu]);

  useEffect(() => {
    // 活动工作区变化时自动展开
    if (workspace) setExpanded((prev) => ({ ...prev, [workspace]: true }));
  }, [workspace]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-col gap-1 p-3">
        <button
          type="button"
          className="btn h-9 w-full justify-start px-3 font-semibold"
          style={{ background: 'var(--surface)' }}
          disabled={running || !workspace}
          onClick={() => void newSession()}
        >
          <PlusIcon size={15} />
          新会话
        </button>
      </div>

      <div className="scroll-thin flex-1 overflow-y-auto px-2 pb-2">
        <div className="mt-1 flex items-center justify-between px-2 py-1">
          <span className="text-[11px] font-semibold tracking-wide" style={{ color: 'var(--faint)' }}>
            工作区
          </span>
        </div>
        <button
          type="button"
          className="btn btn-ghost mb-1 h-7 w-full justify-start px-2 text-xs"
          title="新建工作区"
          disabled={running}
          onClick={() => void chooseWorkspace()}
        >
          <PlusIcon size={13} />
          新建工作区
        </button>

        <div className="flex flex-col gap-1">
          {workspaceSessions.length === 0 && (
            <div className="px-2 py-1 text-[11px]" style={{ color: 'var(--faint)' }}>
              还没有最近工作区
            </div>
          )}
          {workspaceSessions.map((group) => {
            const activeWorkspace = group.workspace === workspace;
            const isExpanded = expanded[group.workspace] ?? activeWorkspace;
            const label = group.name || basename(group.workspace);
            return (
              <div
                key={group.workspace}
                className="rounded-md"
                style={{ background: activeWorkspace ? 'var(--surface)' : 'transparent' }}
              >
                <div
                  className="flex items-center gap-1 rounded-md px-1 py-1.5 text-xs"
                  style={{
                    background: activeWorkspace ? 'var(--selected)' : 'transparent',
                    color: activeWorkspace ? 'var(--text)' : 'var(--muted)',
                    fontWeight: activeWorkspace ? 600 : 400,
                  }}
                  title={group.workspace}
                >
                  <button
                    type="button"
                    className="btn btn-ghost h-6 w-5 shrink-0 px-0"
                    title={isExpanded ? '折叠' : '展开'}
                    aria-label={isExpanded ? '折叠工作区' : '展开工作区'}
                    onClick={() =>
                      setExpanded((prev) => ({ ...prev, [group.workspace]: !isExpanded }))
                    }
                  >
                    <ChevronIcon
                      size={12}
                      className={isExpanded ? 'rotate-90 transition-transform' : 'transition-transform'}
                    />
                  </button>
                  <FolderIcon size={13} />
                  <span className="min-w-0 flex-1 truncate">{label}</span>
                  <button
                    type="button"
                    className="btn btn-ghost h-6 w-5 shrink-0 px-0"
                    title={`在 ${label} 中新建会话`}
                    aria-label={`在 ${label} 中新建会话`}
                    disabled={running}
                    onClick={() => void newSessionInWorkspace(group.workspace)}
                  >
                    <PlusIcon size={12} />
                  </button>
                </div>
                {isExpanded && (
                  <div className="ml-4 flex flex-col gap-0.5 border-l pl-1 pb-1" style={{ borderColor: 'var(--border)' }}>
                    {group.sessions.length === 0 && (
                      <div className="px-2 py-1 text-[11px]" style={{ color: 'var(--faint)' }}>
                        暂无会话
                      </div>
                    )}
                    {group.sessions.map((item) => {
                      const active = session?.id === item.id && group.workspace === workspace;
                      return (
                        <button
                          key={item.id}
                          type="button"
                          className="flex w-full items-center rounded-md px-2 py-1.5 text-left text-xs"
                          style={{
                            background: active ? 'var(--selected)' : 'transparent',
                            color: active ? 'var(--text)' : 'var(--muted)',
                            fontWeight: active ? 600 : 400,
                          }}
                          title={item.title || '新会话'}
                          disabled={running}
                          onClick={() => void openSessionInWorkspace(group.workspace, item.id)}
                          onContextMenu={(event) => {
                            event.preventDefault();
                            setMenu({
                              x: event.clientX,
                              y: event.clientY,
                              sessionId: item.id,
                              workspace: group.workspace,
                            });
                          }}
                        >
                          <span className="truncate">{item.title || '新会话'}</span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div className="border-t p-2" style={{ borderColor: 'var(--border)' }}>
        <button
          type="button"
          className="btn btn-ghost h-8 w-full justify-start px-2 text-xs"
          title="设置 (Ctrl+,)"
          onClick={() => openSettings('settings')}
        >
          <GearIcon size={15} />
          设置
        </button>
      </div>

      {menu && (
        <div
          className="fixed z-50 min-w-[150px] rounded-lg border py-1 text-xs shadow-lg"
          style={{ left: menu.x, top: menu.y, background: 'var(--surface)', borderColor: 'var(--border)' }}
          onMouseDown={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            className="flex w-full items-center px-3 py-1.5 text-left hover:bg-[var(--hover)]"
            onClick={() => {
              setMenu(null);
              confirmDeleteSession(menu.sessionId, menu.workspace);
            }}
          >
            删除会话
          </button>
          {session?.id === menu.sessionId && menu.workspace === workspace && (
            <button
              type="button"
              className="flex w-full items-center px-3 py-1.5 text-left hover:bg-[var(--hover)]"
              onClick={() => {
                setMenu(null);
                confirmClearSession();
              }}
            >
              清空当前会话
            </button>
          )}
        </div>
      )}
    </div>
  );
}

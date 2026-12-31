import logoUrl from '../assets/logo.svg';
import { useApp } from '../store';
import { GearIcon, InfoIcon, PanelIcon } from './Icons';

interface Props {
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
}

export default function TopBar({ sidebarOpen, onToggleSidebar }: Props) {
  const openSettings = useApp((s) => s.openSettings);
  const setAboutOpen = useApp((s) => s.setAboutOpen);
  return (
    <header
      className="app-drag flex h-10 shrink-0 items-center gap-2 border-b pr-[150px] pl-2 select-none"
      style={{ background: 'var(--sidebar-bg)', borderColor: 'var(--border)' }}
    >
      <div className="app-no-drag flex items-center gap-2">
        <button
          type="button"
          className="btn btn-ghost h-7 w-7 px-0"
          title={sidebarOpen ? '隐藏侧栏' : '显示侧栏'}
          onClick={onToggleSidebar}
        >
          <PanelIcon size={16} />
        </button>
        <img src={logoUrl} alt="TinyCoder" className="h-5 w-5 rounded-[4px]" draggable={false} />
        <span className="text-sm font-bold tracking-tight">TinyCoder</span>
        <span
          className="rounded px-1.5 py-[1px] text-[9px] font-bold tracking-wider"
          style={{ background: 'var(--text)', color: 'var(--bg)' }}
        >
          HARNESS
        </span>
      </div>
      <div className="flex-1" />
      <div className="app-no-drag flex items-center gap-1">
        <button
          type="button"
          className="btn btn-ghost h-7 px-2 text-xs"
          title="设置 (Ctrl+,)"
          onClick={() => openSettings('settings')}
        >
          <GearIcon size={14} />
          <span>设置</span>
        </button>
        <button
          type="button"
          className="btn btn-ghost h-7 px-2 text-xs"
          title="关于 TinyCoder"
          onClick={() => setAboutOpen(true)}
        >
          <InfoIcon size={14} />
          <span>关于</span>
        </button>
      </div>
    </header>
  );
}

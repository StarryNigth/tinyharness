import logoUrl from '../../assets/logo.svg';
import { useApp } from '../../store';
import { CloseIcon } from '../Icons';

export default function AboutDialog() {
  const open = useApp((s) => s.aboutOpen);
  const appVersion = useApp((s) => s.appVersion);
  const setAboutOpen = useApp((s) => s.setAboutOpen);
  if (!open) return null;
  return (
    <div className="dialog-overlay" onMouseDown={(event) => event.target === event.currentTarget && setAboutOpen(false)}>
      <div className="dialog-card w-[340px] max-w-full">
        <div className="flex items-center justify-between px-4 pt-3">
          <span className="text-xs font-semibold" style={{ color: 'var(--muted)' }}>
            关于
          </span>
          <button type="button" className="btn btn-ghost h-7 w-7 px-0" onClick={() => setAboutOpen(false)}>
            <CloseIcon size={15} />
          </button>
        </div>
        <div className="flex flex-col items-center px-6 pt-2 pb-6 text-center">
          <img src={logoUrl} alt="TinyCoder" className="h-16 w-16 rounded-xl shadow-md" draggable={false} />
          <div className="mt-3 text-lg font-bold">TinyCoder</div>
          <div className="mt-1 text-xs" style={{ color: 'var(--muted)' }}>
            版本 {appVersion || '0.1.0'}
          </div>
          <div className="mt-3 text-xs leading-relaxed" style={{ color: 'var(--muted)' }}>
            极简的本地 AI 编程助手桌面端
            <br />
            Electron 外壳 + React 界面 + Python 本地 Host
          </div>
          <button type="button" className="btn btn-primary mt-5 w-full" onClick={() => setAboutOpen(false)}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}

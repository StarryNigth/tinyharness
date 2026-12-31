import { useApp } from '../../store';

export default function ConfirmDialog() {
  const dialog = useApp((s) => s.confirmDialog);
  const closeConfirm = useApp((s) => s.closeConfirm);
  const confirmAccept = useApp((s) => s.confirmAccept);
  if (!dialog) return null;
  return (
    <div className="dialog-overlay" style={{ zIndex: 80 }} onMouseDown={(event) => event.target === event.currentTarget && closeConfirm()}>
      <div className="dialog-card w-[420px] max-w-full">
        <div className="px-4 pt-4 pb-2 text-sm font-bold">{dialog.title}</div>
        <div className="px-4 pb-4 text-xs whitespace-pre-wrap" style={{ color: 'var(--muted)' }}>
          {dialog.message}
        </div>
        <div className="flex justify-end gap-2 border-t px-4 py-3" style={{ borderColor: 'var(--border)' }}>
          <button type="button" className="btn text-xs" onClick={closeConfirm}>
            取消
          </button>
          <button type="button" className="btn btn-danger text-xs" onClick={() => void confirmAccept()}>
            {dialog.confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

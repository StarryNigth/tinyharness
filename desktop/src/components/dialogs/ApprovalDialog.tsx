import { useApp } from '../../store';
import { formatArgs } from '../../lib/chat';

export default function ApprovalDialog() {
  const approval = useApp((s) => s.approval);
  const resolveApproval = useApp((s) => s.resolveApproval);
  if (!approval) return null;
  return (
    <div className="dialog-overlay" style={{ zIndex: 70 }}>
      <div className="dialog-card w-[540px] max-w-full">
        <div className="border-b px-4 py-3" style={{ borderColor: 'var(--border)' }}>
          <div className="text-sm font-bold">审批请求</div>
          <div className="mt-1 text-xs" style={{ color: 'var(--muted)' }}>
            助手请求执行一个可能修改文件或执行命令的工具
          </div>
          {approval.task_id && (
            <div className="mt-1 text-xs" style={{ color: 'var(--muted)' }}>
              来源：子Agent 任务 <span className="font-mono">{approval.task_id}</span>
            </div>
          )}
        </div>
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-4 py-3 text-xs">
          <div className="mb-2">
            工具：
            <span
              className="ml-1 rounded px-1.5 py-[1px] font-mono font-semibold"
              style={{ background: 'var(--surface-alt)', color: 'var(--text)' }}
            >
              {approval.name}
            </span>
          </div>
          <div className="mb-1 font-semibold" style={{ color: 'var(--muted)' }}>
            参数：
          </div>
          <pre
            className="scroll-thin max-h-48 overflow-auto rounded-lg p-2.5 text-[11.5px] whitespace-pre-wrap break-all"
            style={{ background: 'var(--code-bg)', border: '1px solid var(--border)' }}
          >
            {formatArgs(approval.args) || '（无参数）'}
          </pre>
          {approval.preview && (
            <>
              <div className="mt-3 mb-1 font-semibold" style={{ color: 'var(--muted)' }}>
                变更预览：
              </div>
              <pre
                className="scroll-thin max-h-56 overflow-auto rounded-lg p-2.5 text-[11.5px] whitespace-pre-wrap break-all"
                style={{ background: 'var(--code-bg)', border: '1px solid var(--border)' }}
              >
                {approval.preview}
              </pre>
            </>
          )}
        </div>
        <div
          className="flex flex-wrap items-center justify-end gap-2 border-t px-4 py-3"
          style={{ borderColor: 'var(--border)' }}
        >
          <button type="button" className="btn btn-ghost text-xs" onClick={() => void resolveApproval('always_allow')}>
            本轮总是允许该工具
          </button>
          <div className="flex-1" />
          <button type="button" className="btn text-xs" onClick={() => void resolveApproval('deny')}>
            拒绝
          </button>
          <button type="button" className="btn btn-primary text-xs" onClick={() => void resolveApproval('allow')}>
            允许
          </button>
        </div>
      </div>
    </div>
  );
}

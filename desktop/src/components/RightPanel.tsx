import { useApp } from '../store';
import type { Todo } from '../types';

const STATUS_ORDER = ['正在进行', '未完成', '失败', '已完成'];

export function todoMarker(status: string): string {
  if (status === '已完成') return '✓';
  if (status === '正在进行') return '~';
  if (status === '失败') return '×';
  return '○';
}

function todoCounts(todos: Todo[]) {
  const total = todos.length;
  const done = todos.filter((t) => t.status === '已完成').length;
  const active = todos.filter((t) => t.status === '正在进行').length;
  const failed = todos.filter((t) => t.status === '失败').length;
  const pending = total - done - active - failed;
  return { total, done, active, failed, pending };
}

export function todoSummary(todos: Todo[]): string {
  const { total, done, active, failed, pending } = todoCounts(todos);
  return `共 ${total} 项 · 进行中 ${active} · 已完成 ${done} · 失败 ${failed} · 未完成 ${pending}`;
}

export function sortTodos(todos: Todo[]): Todo[] {
  const rank = (status: string) => {
    const index = STATUS_ORDER.indexOf(status);
    return index === -1 ? STATUS_ORDER.length : index;
  };
  return [...todos].sort((a, b) => rank(a.status) - rank(b.status));
}

function statusColor(status: string): string {
  if (status === '已完成') return 'var(--success)';
  if (status === '正在进行') return 'var(--accent)';
  if (status === '失败') return 'var(--danger)';
  return 'var(--faint)';
}

function statusBackground(status: string): string {
  if (status === '失败') return 'color-mix(in srgb, var(--danger) 12%, transparent)';
  if (status === '已完成') return 'var(--surface-alt)';
  return 'var(--surface)';
}

export default function RightPanel() {
  const session = useApp((s) => s.session);
  const todos = session?.todos || [];
  const sorted = sortTodos(todos);
  const counts = todoCounts(todos);
  const percent = counts.total > 0 ? Math.round((counts.done / counts.total) * 100) : 0;
  return (
    <div className="flex h-full flex-col p-3">
      <div className="mb-2 text-[11px] font-semibold tracking-wide" style={{ color: 'var(--faint)' }}>
        任务计划
      </div>
      {todos.length === 0 ? (
        <div className="text-[11.5px]" style={{ color: 'var(--faint)' }}>
          暂无任务计划
        </div>
      ) : (
        <>
          <div className="mb-1 text-[11px]" style={{ color: 'var(--muted)' }}>
            {todoSummary(todos)}
          </div>
          <div
            className="mb-2 h-1.5 w-full overflow-hidden rounded-full"
            style={{ background: 'var(--surface-alt)' }}
            title={`已完成 ${counts.done}/${counts.total}`}
          >
            <div
              className="h-full rounded-full transition-all"
              style={{ width: `${percent}%`, background: 'var(--success)' }}
            />
          </div>
          <div className="scroll-thin flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto">
            {sorted.map((todo) => {
              const done = todo.status === '已完成';
              const failed = todo.status === '失败';
              return (
                <div
                  key={todo.name}
                  className="rounded-lg border px-2 py-1.5 text-xs"
                  style={{
                    borderColor: failed ? 'var(--danger)' : 'var(--border)',
                    background: statusBackground(todo.status),
                    opacity: done ? 0.65 : 1,
                  }}
                >
                  <div className="flex items-start gap-2">
                    <span
                      className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md font-mono text-[11px] font-bold"
                      style={{
                        color: statusColor(todo.status),
                        background: 'var(--bg)',
                      }}
                    >
                      {todoMarker(todo.status)}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div
                        className="break-words"
                        style={{
                          fontWeight: 600,
                          textDecoration: done ? 'line-through' : 'none',
                          color: failed ? 'var(--danger)' : done ? 'var(--muted)' : 'var(--text)',
                        }}
                      >
                        {todo.name}
                      </div>
                      {todo.description && (
                        <div className="mt-0.5 break-words text-[11px]" style={{ color: 'var(--muted)' }}>
                          {todo.description}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}

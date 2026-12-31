import { useEffect, useRef, useState } from 'react';
import { formatDuration } from '../lib/chat';
import type { DelegationStep } from '../types';

export interface DelegationCardData {
  callId: string;
  taskId: string;
  role: string;
  title: string;
  mode: string;
  status: string;
  elapsedMs: number;
  tokensEstimated: number;
  tokensInput: number;
  tokensOutput: number;
  tokensFinal: boolean;
  steps: DelegationStep[];
  resultSummary: string;
  error: string;
}

const TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled']);

export function delegationStatusLabel(status: string): string {
  if (status === 'queued') return '排队中';
  if (status === 'running') return '运行中';
  if (status === 'waiting_approval') return '等待审批';
  if (status === 'completed') return '已完成';
  if (status === 'failed') return '失败';
  if (status === 'cancelled') return '已取消';
  return status || '等待中';
}

export function delegationFlowText(data: {
  role: string;
  title: string;
  status: string;
  mode: string;
}): string {
  const who = `${data.role || '子Agent'}${data.title ? `（${data.title}）` : ''}`;
  if (data.status === 'completed') return `主流程：已收到 ${who}的结果，继续整理回复…`;
  if (data.status === 'failed') return `主流程：${who} 委派失败`;
  if (data.status === 'cancelled') return `主流程：${who} 委派已取消`;
  if (data.status === 'waiting_approval') return `主流程：等待 ${who} 的工具审批…`;
  if (data.status === 'queued') return `主流程：已委派 ${who}，排队等待执行…`;
  return `主流程：已委派 ${who}，等待结果中…`;
}

export function delegationTokenText(data: {
  status: string;
  tokensEstimated: number;
  tokensInput: number;
  tokensOutput: number;
  tokensFinal: boolean;
}): string {
  if (data.tokensFinal) {
    return `${data.tokensInput + data.tokensOutput} tokens`;
  }
  return `≈ ${Math.max(0, data.tokensEstimated)} tokens`;
}

export function stepMarker(status: string, ok: boolean, denied: boolean): string {
  if (denied) return '拒绝';
  if (status === 'running') return '…';
  return ok ? '✓' : '×';
}

export default function DelegationCard({ data }: { data: DelegationCardData }) {
  const terminal = TERMINAL_STATUSES.has(data.status);
  const [now, setNow] = useState(() => Date.now());
  const baseRef = useRef({ elapsedMs: data.elapsedMs, at: Date.now() });

  useEffect(() => {
    baseRef.current = { elapsedMs: data.elapsedMs, at: Date.now() };
    setNow(Date.now());
  }, [data.elapsedMs, data.status]);

  useEffect(() => {
    if (terminal) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [terminal]);

  const elapsed = terminal
    ? data.elapsedMs
    : Math.max(data.elapsedMs, baseRef.current.elapsedMs + Math.max(0, now - baseRef.current.at));
  const statusColor =
    data.status === 'completed'
      ? 'var(--success)'
      : data.status === 'failed' || data.status === 'cancelled'
        ? 'var(--danger)'
        : 'var(--accent)';
  const modeLabel = data.mode === 'sync' ? '同步' : '异步';

  return (
    <div
      className="rounded-xl border text-xs"
      style={{
        borderColor: statusColor,
        background: 'var(--surface)',
      }}
      data-delegation-task={data.taskId || data.callId}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <span
          className="rounded-md px-1.5 py-0.5 text-[10px] font-semibold"
          style={{ background: 'color-mix(in srgb, var(--accent) 14%, transparent)', color: 'var(--accent)' }}
        >
          {modeLabel}委派
        </span>
        <span className="font-semibold" style={{ color: 'var(--text)' }}>
          {data.role || '子Agent'}
        </span>
        {data.title && (
          <span className="min-w-0 flex-1 truncate" style={{ color: 'var(--muted)' }}>
            {data.title}
          </span>
        )}
        <span className="flex-1" />
        <span className="shrink-0 font-semibold" style={{ color: statusColor }}>
          {delegationStatusLabel(data.status)}
        </span>
      </div>

      <div
        className="border-t px-3 py-1.5 text-[11.5px]"
        style={{ borderColor: 'var(--border)', color: 'var(--muted)' }}
      >
        {delegationFlowText(data)}
      </div>

      {data.steps.length > 0 && (
        <div className="flex flex-col gap-1 border-t px-3 py-2" style={{ borderColor: 'var(--border)' }}>
          {data.steps.map((step, index) => (
            <div key={`${step.call_id || step.name}-${index}`} className="flex items-center gap-2 text-[11.5px]">
              <span
                className="w-6 shrink-0 text-center font-mono font-semibold"
                style={{
                  color: step.denied || (step.status !== 'running' && !step.ok) ? 'var(--danger)' : step.status === 'running' ? 'var(--accent)' : 'var(--success)',
                }}
              >
                {stepMarker(step.status, step.ok, step.denied)}
              </span>
              <span className="shrink-0 font-mono font-semibold" style={{ color: 'var(--text)' }}>
                {step.name}
              </span>
              <span className="min-w-0 flex-1 truncate" style={{ color: 'var(--muted)' }} title={step.args_summary}>
                {step.args_summary}
              </span>
              {step.elapsed_ms > 0 && (
                <span className="shrink-0" style={{ color: 'var(--faint)' }}>
                  {formatDuration(step.elapsed_ms)}
                </span>
              )}
            </div>
          ))}
        </div>
      )}

      <div
        className="flex flex-wrap items-center gap-2 border-t px-3 py-1.5 text-[11px]"
        style={{ borderColor: 'var(--border)', color: 'var(--muted)' }}
      >
        <span title="子Agent 已耗时">耗时 {formatDuration(elapsed)}</span>
        <span
          title={
            data.tokensFinal
              ? `输入 ${data.tokensInput} + 输出 ${data.tokensOutput} tokens（模型真实用量校准）`
              : '运行中按流式输出实时估算，结束后按模型真实用量校准'
          }
        >
          {delegationTokenText(data)}{' '}
          <span
            className="rounded px-1 text-[10px] font-semibold"
            style={{
              background: data.tokensFinal ? 'var(--surface-alt)' : 'var(--warn-bg)',
              color: data.tokensFinal ? 'var(--success)' : 'var(--warn-text)',
            }}
          >
            {data.tokensFinal ? '已校准' : '估算'}
          </span>
        </span>
      </div>

      {(data.resultSummary || data.error) && (
        <div className="border-t px-3 py-2" style={{ borderColor: 'var(--border)' }}>
          {data.error && (
            <div className="whitespace-pre-wrap break-words" style={{ color: 'var(--danger)' }}>
              {data.error}
            </div>
          )}
          {data.resultSummary && (
            <div
              className="scroll-thin max-h-48 overflow-auto whitespace-pre-wrap break-words text-[11.5px]"
              style={{ color: 'var(--text)' }}
            >
              {data.resultSummary}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

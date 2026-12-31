import type {
  DelegationLive,
  DelegationRecord,
  DelegationStep,
  EngineEvent,
  LiveItem,
  Notice,
  WireMessage,
} from '../types';

export const DELEGATION_TOOL_NAMES = new Set(['delegate_task', 'start_delegation']);

export type ChatItem =
  | { kind: 'user'; id: string; text: string }
  | { kind: 'assistant'; id: string; text: string }
  | {
      kind: 'tool';
      id: string;
      callId: string;
      name: string;
      args: Record<string, unknown>;
      done: boolean;
      content?: string;
      elapsedMs?: number;
      ok?: boolean;
      denied?: boolean;
    }
  | {
      kind: 'delegation';
      id: string;
      callId: string;
      taskId: string;
      role: string;
      title: string;
      mode: 'sync' | 'async' | string;
      status: string;
      elapsedMs: number;
      tokensEstimated: number;
      tokensInput: number;
      tokensOutput: number;
      tokensFinal: boolean;
      steps: DelegationStep[];
      resultSummary: string;
      error: string;
      updatedAt: string;
    };

const DENIED_MARK = '用户拒绝了该工具调用';

export function normalizeSteps(raw: unknown): DelegationStep[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      call_id: String(item.call_id || ''),
      name: String(item.name || ''),
      args_summary: String(item.args_summary || ''),
      status: String(item.status || 'done'),
      elapsed_ms: Number(item.elapsed_ms || 0),
      ok: Boolean(item.ok ?? true),
      denied: Boolean(item.denied ?? false),
    }));
}

export function delegationChatItem(record: DelegationRecord, id = `delegation-${record.call_id || record.task_id}`): Extract<ChatItem, { kind: 'delegation' }> {
  return {
    kind: 'delegation',
    id,
    callId: String(record.call_id || ''),
    taskId: String(record.task_id || ''),
    role: String(record.role || ''),
    title: String(record.title || ''),
    mode: String(record.mode || 'async'),
    status: String(record.status || ''),
    elapsedMs: Number(record.elapsed_ms || 0),
    tokensEstimated: Number(record.tokens_estimated || 0),
    tokensInput: Number(record.tokens_input || 0),
    tokensOutput: Number(record.tokens_output || 0),
    tokensFinal: Boolean(record.tokens_final),
    steps: normalizeSteps(record.steps),
    resultSummary: String(record.result?.summary || ''),
    error: String(record.error || ''),
    updatedAt: String(record.updated_at || ''),
  };
}

export function buildChatItems(messages: WireMessage[], delegations: DelegationRecord[] = []): ChatItem[] {
  const items: ChatItem[] = [];
  const toolByCall = new Map<string, Extract<ChatItem, { kind: 'tool' }>>();
  const delegationByCall = new Map<string, Extract<ChatItem, { kind: 'delegation' }>>();
  const recordsByCall = new Map<string, DelegationRecord>();
  for (const record of delegations || []) {
    if (record && record.call_id) recordsByCall.set(String(record.call_id), record);
  }
  messages.forEach((message, index) => {
    if (message.type === 'human') {
      items.push({ kind: 'user', id: message.id || `user-${index}`, text: message.content });
    } else if (message.type === 'ai') {
      if (message.content && message.content.trim()) {
        items.push({ kind: 'assistant', id: message.id || `ai-${index}`, text: message.content });
      }
      for (const call of message.tool_calls || []) {
        if (DELEGATION_TOOL_NAMES.has(call.name)) {
          const record = call.id ? recordsByCall.get(call.id) : undefined;
          if (record) {
            const item = delegationChatItem(record, `delegation-${call.id || index}`);
            items.push(item);
            if (call.id) delegationByCall.set(call.id, item);
            continue;
          }
        }
        const item: Extract<ChatItem, { kind: 'tool' }> = {
          kind: 'tool',
          id: `tool-${call.id || `${index}`}`,
          callId: call.id,
          name: call.name,
          args: call.args || {},
          done: false,
        };
        items.push(item);
        if (call.id) toolByCall.set(call.id, item);
      }
    } else if (message.type === 'tool') {
      if (!(message.tool_call_id && delegationByCall.has(message.tool_call_id))) {
        // 委派调用的工具结果不渲染成通用工具行；结果摘要由委派记录/卡片展示
        const target = message.tool_call_id ? toolByCall.get(message.tool_call_id) : undefined;
        if (target) {
          const content = message.content || '';
          target.done = true;
          target.content = content;
          target.denied = content.includes(DENIED_MARK);
          target.ok = !target.denied && message.status !== 'error' && !content.startsWith('Error:');
        }
      }
    }
  });
  return items;
}

export function messageContentFromDict(message: unknown): string {
  if (!message || typeof message !== 'object') return '';
  const data = (message as Record<string, unknown>).data;
  const content = data && typeof data === 'object' ? (data as Record<string, unknown>).content : '';
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map((block) => {
        if (typeof block === 'string') return block;
        if (block && typeof block === 'object' && typeof (block as Record<string, unknown>).text === 'string') {
          return String((block as Record<string, unknown>).text);
        }
        return '';
      })
      .join('');
  }
  return '';
}

export function applyLiveEvent(items: LiveItem[], event: EngineEvent): LiveItem[] {
  const payload = event.payload || {};
  if (event.type === 'Token') {
    const text = String(payload.text || '');
    if (!text) return items;
    const next = [...items];
    const last = next[next.length - 1];
    if (last && last.kind === 'assistant' && last.streaming) {
      next[next.length - 1] = { ...last, text: last.text + text };
    } else {
      next.push({ kind: 'assistant', id: `live-ai-${event.seq}`, text, streaming: true });
    }
    return next;
  }
  if (event.type === 'MessageComplete') {
    const content = messageContentFromDict(payload.message);
    const next = [...items];
    let idx = -1;
    for (let i = next.length - 1; i >= 0; i--) {
      const item = next[i];
      if (item.kind === 'assistant' && item.streaming) {
        idx = i;
        break;
      }
    }
    if (idx >= 0) {
      const current = next[idx] as Extract<LiveItem, { kind: 'assistant' }>;
      if (!content && !current.text) {
        next.splice(idx, 1);
      } else {
        next[idx] = { ...current, text: content || current.text, streaming: false };
      }
    } else if (content) {
      next.push({ kind: 'assistant', id: `live-ai-${event.seq}`, text: content, streaming: false });
    }
    return next;
  }
  if (event.type === 'ToolStarted') {
    const callId = String(payload.call_id || '');
    const name = String(payload.name || '');
    const args = (payload.args as Record<string, unknown>) || {};
    if (DELEGATION_TOOL_NAMES.has(name)) {
      const role = String(args.role || '');
      const title = String(args.title || args.goal || '');
      return [
        ...items,
        {
          kind: 'delegation',
          id: `live-delegation-${callId || event.seq}`,
          callId,
          taskId: '',
          role,
          title,
          mode: name === 'delegate_task' ? 'sync' : 'async',
          status: 'running',
          elapsedMs: 0,
          tokensEstimated: 0,
          tokensInput: 0,
          tokensOutput: 0,
          tokensFinal: false,
          steps: [],
          resultSummary: '',
          error: '',
          updatedAt: '',
        },
      ];
    }
    return [
      ...items,
      {
        kind: 'tool',
        id: `live-tool-${callId || event.seq}`,
        callId,
        name,
        args,
        status: 'running',
      },
    ];
  }
  if (event.type === 'ToolFinished') {
    const callId = String(payload.call_id || '');
    const finishedName = String(payload.name || '');
    if (DELEGATION_TOOL_NAMES.has(finishedName)) {
      // 委派卡片由委派生命周期/进度事件更新，不追加通用工具行
      return items;
    }
    let found = -1;
    for (let i = items.length - 1; i >= 0; i--) {
      const item = items[i];
      if (item.kind === 'tool' && item.callId === callId) {
        found = i;
        break;
      }
    }
    const finished: Extract<LiveItem, { kind: 'tool' }> = {
      kind: 'tool',
      id: found >= 0 ? (items[found] as Extract<LiveItem, { kind: 'tool' }>).id : `live-tool-${callId || event.seq}`,
      callId,
      name: String(payload.name || ''),
      args: found >= 0 ? (items[found] as Extract<LiveItem, { kind: 'tool' }>).args : {},
      status: 'done',
      content: String(payload.content || ''),
      elapsedMs: Number(payload.elapsed_ms || 0),
      ok: Boolean(payload.ok),
      denied: Boolean(payload.denied),
    };
    if (found >= 0) {
      const next = [...items];
      next[found] = finished;
      return next;
    }
    return [...items, finished];
  }
  return items;
}

export function syncLiveDelegation(items: LiveItem[], live: DelegationLive): LiveItem[] {
  let index = -1;
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i];
    if (item.kind !== 'delegation') continue;
    if ((live.callId && item.callId === live.callId) || (live.taskId && item.taskId === live.taskId)) {
      index = i;
      break;
    }
  }
  const nextItem: Extract<LiveItem, { kind: 'delegation' }> = {
    kind: 'delegation',
    id: index >= 0 ? (items[index] as Extract<LiveItem, { kind: 'delegation' }>).id : `live-delegation-${live.callId || live.taskId}`,
    callId: live.callId,
    taskId: live.taskId,
    role: live.role,
    title: live.title,
    mode: live.mode,
    status: live.status,
    elapsedMs: live.elapsedMs,
    tokensEstimated: live.tokensEstimated,
    tokensInput: live.tokensInput,
    tokensOutput: live.tokensOutput,
    tokensFinal: live.tokensFinal,
    steps: live.steps,
    resultSummary: live.resultSummary,
    error: live.error,
    updatedAt: live.updatedAt,
  };
  if (index >= 0) {
    const next = [...items];
    next[index] = nextItem;
    return next;
  }
  return items;
}

export function noticeFromEvent(event: EngineEvent): Notice | null {
  const payload = event.payload || {};
  const id = `${event.type}-${event.turn_id || ''}-${event.seq}`;
  if (event.type === 'CompactionNotice') {
    const where = payload.snapshot_path ? `，原文快照：${payload.snapshot_path}` : '';
    const before = Number(payload.tokens_before || 0).toLocaleString('en-US');
    const text = payload.summary_enabled
      ? `(上下文占用约 ${before} tokens：${payload.summarized_count} 条旧消息已压缩进摘要${where})`
      : `(上下文占用约 ${before} tokens：${payload.dropped_count} 条旧消息已丢弃，摘要功能已关闭${where})`;
    return { id, tone: 'info', text };
  }
  if (event.type === 'SummaryFailed') {
    return { id, tone: 'warn', text: `(摘要失败，沿用原摘要继续：${payload.error})` };
  }
  if (event.type === 'ErrorEvent') {
    return { id, tone: 'error', text: `Error: ${payload.message}` };
  }
  if (event.type === 'MaxTurnsReached') {
    return {
      id,
      tone: 'warn',
      text: `(本次激活已达到最大模型调用次数 ${payload.limit ?? 0} 轮，已停止；可继续发送消息)`,
    };
  }
  if (event.type === 'ToolFinished' && payload.offloaded_path) {
    const tokens = Number(payload.full_output_tokens || 0).toLocaleString('en-US');
    return { id, tone: 'info', text: `(${payload.name} 输出约 ${tokens} tokens，已落盘：${payload.offloaded_path})` };
  }
  return null;
}

export function formatArgs(args: Record<string, unknown>): string {
  if (!args || Object.keys(args).length === 0) return '';
  const entries = Object.entries(args);
  return entries
    .map(([key, value]) => {
      let text: string;
      if (typeof value === 'string') text = value;
      else {
        try {
          text = JSON.stringify(value, null, 2);
        } catch {
          text = String(value);
        }
      }
      if (text.length > 400) text = `${text.slice(0, 400)}…`;
      return `${key}: ${text}`;
    })
    .join('\n');
}

export function argsSummary(args: Record<string, unknown>): string {
  if (!args) return '';
  const preferred = ['cmd', 'file_path', 'path', 'name', 'pattern'];
  for (const key of preferred) {
    if (typeof args[key] === 'string' && args[key]) {
      const value = String(args[key]);
      return `${key}=${value.length > 80 ? `${value.slice(0, 80)}…` : value}`;
    }
  }
  const first = Object.entries(args)[0];
  if (!first) return '';
  const value = typeof first[1] === 'string' ? first[1] : JSON.stringify(first[1]);
  const text = `${first[0]}=${value}`;
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
}

export function formatDuration(ms: number | undefined): string {
  if (ms === undefined || ms === null) return '';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

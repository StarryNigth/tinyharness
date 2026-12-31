import type {
  ContextInfo,
  ModelChanges,
  ModelStatus,
  SessionPatch,
  SessionState,
  SessionSummary,
  Settings,
  WorkspaceSessionGroup,
} from '../types';

export interface ModelState {
  workspace: string;
  session: SessionState | null;
  sessions: SessionSummary[];
  workspaceSessions: WorkspaceSessionGroup[];
  warnings: string[];
  memory: string;
  context: ContextInfo | null;
  settings: Settings | null;
  modelStatus: ModelStatus | null;
}

const EMPTY_SESSION: SessionState = {
  id: '',
  title: '新会话',
  workspace: '',
  created_at: '',
  updated_at: '',
  messages: [],
  summary: '',
  todos: [],
  context_snapshots: [],
};

function mergeSession(current: SessionState | null, patch: SessionPatch | null | undefined): SessionState | null {
  if (patch === undefined) return current;
  if (patch === null) return null;
  if (!current || current.id !== patch.id) return { ...EMPTY_SESSION, ...patch };
  return { ...current, ...patch };
}

/**
 * 唯一的模型应用路径：把 Host 的 model_changed 切片补丁合并进前端状态。
 * - session 切片按 id 浅合并（当前没有会话或切到别的会话时以空会话为底重建）
 * - 其它切片整体替换；未出现在 changes 里的切片保持不变
 */
export function applyModelChanges(state: ModelState, changes: ModelChanges): ModelState {
  const next: ModelState = { ...state };
  if ('workspace' in changes) next.workspace = changes.workspace ?? '';
  if ('session' in changes) next.session = mergeSession(state.session, changes.session);
  if ('sessions' in changes) next.sessions = changes.sessions ?? [];
  if ('workspace_sessions' in changes) next.workspaceSessions = changes.workspace_sessions ?? [];
  if ('warnings' in changes) next.warnings = changes.warnings ?? [];
  if ('memory' in changes) next.memory = changes.memory ?? '';
  if ('context' in changes) next.context = changes.context ?? null;
  if ('settings' in changes) next.settings = changes.settings ?? null;
  if ('status' in changes) next.modelStatus = changes.status ?? null;
  return next;
}

/** 根据 revision 判断收到的一帧/快照该如何处理 */
export function revisionDecision(last: number, incoming: number): 'ignore' | 'apply' | 'resync' {
  if (!Number.isFinite(incoming) || incoming <= last) return 'ignore';
  if (incoming === last + 1) return 'apply';
  return 'resync';
}

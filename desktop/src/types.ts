export type ThemeOption = 'system' | 'light' | 'dark';
export type ApprovalMode = 'ask' | 'workspace' | 'auto';
export type ReasoningEffort = 'default' | 'low' | 'medium' | 'high';

export interface ModelProfile {
  id: string;
  model_name: string;
  api_key: string;
  base_url: string;
  reasoning_effort: ReasoningEffort;
}

export interface Settings {
  api_key: string;
  api_url: string;
  model_name: string;
  models?: ModelProfile[];
  active_model_id?: string;
  search_api_key: string;
  theme: ThemeOption;
  approval_mode: ApprovalMode;
  recent_workspaces: string[];
  last_workspace: string;
  has_api_key: boolean;
}

export interface Todo {
  name: string;
  description: string;
  status: string;
}

export interface ToolCall {
  id: string;
  name: string;
  args: Record<string, unknown>;
}

export interface WireMessage {
  id: string;
  type: 'human' | 'ai' | 'tool' | 'system' | 'message';
  content: string;
  tool_calls?: ToolCall[];
  tool_call_id?: string;
  name?: string;
  status?: string;
}

export interface DelegationStep {
  call_id: string;
  name: string;
  args_summary: string;
  status: 'running' | 'done' | string;
  elapsed_ms: number;
  ok: boolean;
  denied: boolean;
}

export interface DelegationRecord {
  task_id: string;
  role: string;
  title: string;
  goal: string;
  tools: string[];
  status: string;
  created_at: string;
  updated_at: string;
  result?: { summary?: string } | null;
  error?: string;
  call_id?: string;
  mode?: 'sync' | 'async' | string;
  elapsed_ms?: number;
  tokens_estimated?: number;
  tokens_input?: number;
  tokens_output?: number;
  tokens_final?: boolean;
  steps?: DelegationStep[];
}

export interface DelegationLive {
  taskId: string;
  callId: string;
  mode: 'sync' | 'async' | string;
  role: string;
  title: string;
  goal: string;
  tools: string[];
  status: string;
  elapsedMs: number;
  tokensEstimated: number;
  tokensInput: number;
  tokensOutput: number;
  tokensFinal: boolean;
  steps: DelegationStep[];
  resultSummary: string;
  error: string;
  createdAt: string;
  updatedAt: string;
}

export interface SessionState {
  id: string;
  title: string;
  workspace: string;
  created_at: string;
  updated_at: string;
  messages: WireMessage[];
  summary: string;
  todos: Todo[];
  context_snapshots: string[];
  delegations?: DelegationRecord[];
}

export interface SessionSummary {
  id: string;
  title: string;
  workspace: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface WorkspaceSessionGroup {
  workspace: string;
  name: string;
  sessions: SessionSummary[];
}

export interface ContextInfo {
  used_tokens: number;
  window_tokens: number;
  percent: number;
  trigger_tokens: number;
  trigger_ratio: number;
  message_count: number;
  summary_tokens: number;
  snapshots: string[];
  summary: string;
  summary_enabled: boolean;
}

export interface CommandInfo {
  name: string;
  description: string;
}

export interface WorkspacePayload {
  workspace: string;
  session: SessionState | null;
  sessions: SessionSummary[];
  workspace_sessions?: WorkspaceSessionGroup[];
  warnings: string[];
  memory: string;
  context: ContextInfo | null;
  settings: Settings;
  status?: ModelStatus | null;
  revision: number;
}

export interface Bootstrap {
  app_version: string;
  settings: Settings;
  workspace: string;
  session: SessionState | null;
  sessions: SessionSummary[];
  workspace_sessions?: WorkspaceSessionGroup[];
  warnings: string[];
  memory: string;
  context: ContextInfo | null;
  commands: CommandInfo[];
  permission_labels: Record<string, string>;
  host_running: boolean;
  status?: ModelStatus | null;
  revision: number;
}

export interface EngineEvent {
  type: string;
  turn_id: string;
  seq: number;
  payload: any;
}

export interface ModelStatus {
  running: boolean;
  turn_id: string;
  session_id: string;
}

/** session 切片是局部补丁：浅合并进当前会话，始终带 id */
export type SessionPatch = Partial<SessionState> & { id: string };

export interface ModelChanges {
  workspace?: string;
  session?: SessionPatch | null;
  sessions?: SessionSummary[];
  workspace_sessions?: WorkspaceSessionGroup[];
  warnings?: string[];
  memory?: string;
  context?: ContextInfo | null;
  settings?: Settings;
  status?: ModelStatus;
}

export interface ModelChangeEvent {
  type: 'model_changed';
  revision: number;
  changes: ModelChanges;
}

export interface Notice {
  id: string;
  tone: 'info' | 'warn' | 'error';
  text: string;
}

export type LiveItem =
  | { kind: 'user'; id: string; text: string }
  | { kind: 'assistant'; id: string; text: string; streaming: boolean }
  | {
      kind: 'tool';
      id: string;
      callId: string;
      name: string;
      args: Record<string, unknown>;
      status: 'running' | 'done';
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

export interface LiveTurn {
  turnId: string;
  items: LiveItem[];
  running: boolean;
  stopped?: boolean;
  messageId?: string;
  reason?: 'user_message' | 'delegation_notification' | string;
}

export interface QueuedMessage {
  id: string;
  text: string;
}

export interface ApprovalRequest {
  request_id: string;
  name: string;
  args: Record<string, unknown>;
  preview: string;
  turn_id: string;
  task_id?: string;
}

export interface WindowInfo {
  hostUrl: string;
  appVersion: string;
  platform: string;
  windowType: 'welcome' | 'main';
}

export type SettingsTab = 'settings' | 'memory' | 'context';

export interface ConfirmRequest {
  title: string;
  message: string;
  confirmLabel: string;
  onConfirm: () => void | Promise<void>;
}

declare global {
  interface Window {
    tinycoder: {
      getWindowInfo(): Promise<WindowInfo>;
      pickFolder(): Promise<string | null>;
      openMain(): Promise<void>;
      setTitleBarTheme(theme: 'light' | 'dark'): void;
      onCommand(callback: (command: string) => void): () => void;
    };
  }
}

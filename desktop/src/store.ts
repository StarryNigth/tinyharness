import { create } from 'zustand';
import { getJson, postJson, putJson, deleteJson, setBaseUrl } from './api';
import {
  applyLiveEvent,
  argsSummary,
  noticeFromEvent,
  normalizeSteps,
  syncLiveDelegation,
} from './lib/chat';
import { applyModelChanges, revisionDecision } from './lib/modelSync';
import { isCompleteCommand } from './lib/slash';
import type {
  ApprovalMode,
  ApprovalRequest,
  Bootstrap,
  CommandInfo,
  ConfirmRequest,
  ContextInfo,
  DelegationLive,
  DelegationRecord,
  DelegationStep,
  EngineEvent,
  LiveItem,
  LiveTurn,
  ModelChangeEvent,
  ModelChanges,
  ModelProfile,
  ModelStatus,
  Notice,
  QueuedMessage,
  ReasoningEffort,
  SessionState,
  SessionSummary,
  Settings,
  SettingsTab,
  ThemeOption,
  WorkspacePayload,
  WorkspaceSessionGroup,
} from './types';

let eventSource: EventSource | null = null;
let noticeSeq = 0;
let orphanEvents: EngineEvent[] = [];

function errorText(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

function sessionEncoding(id: string): string {
  return encodeURIComponent(id);
}

function bootstrapChanges(boot: Bootstrap): ModelChanges {
  return {
    workspace: boot.workspace,
    session: boot.session,
    sessions: boot.sessions,
    workspace_sessions: boot.workspace_sessions ?? [],
    warnings: boot.warnings,
    memory: boot.memory,
    context: boot.context,
    settings: boot.settings,
    status: boot.status ?? {
      running: Boolean(boot.host_running),
      turn_id: '',
      session_id: boot.session?.id || '',
    },
  };
}

function liveDelegationFromRecord(record: DelegationRecord): DelegationLive {
  return {
    taskId: String(record.task_id || ''),
    callId: String(record.call_id || ''),
    mode: String(record.mode || 'async'),
    role: String(record.role || ''),
    title: String(record.title || ''),
    goal: String(record.goal || ''),
    tools: Array.isArray(record.tools) ? record.tools.map(String) : [],
    status: String(record.status || ''),
    elapsedMs: Number(record.elapsed_ms || 0),
    tokensEstimated: Number(record.tokens_estimated || 0),
    tokensInput: Number(record.tokens_input || 0),
    tokensOutput: Number(record.tokens_output || 0),
    tokensFinal: Boolean(record.tokens_final),
    steps: normalizeSteps(record.steps),
    resultSummary: String(record.result?.summary || ''),
    error: String(record.error || ''),
    createdAt: String(record.created_at || ''),
    updatedAt: String(record.updated_at || ''),
  };
}

function recordsToDelegationMap(records: DelegationRecord[] | undefined): Record<string, DelegationLive> {
  const map: Record<string, DelegationLive> = {};
  for (const record of records || []) {
    if (record && record.task_id) map[String(record.task_id)] = liveDelegationFromRecord(record);
  }
  return map;
}

function mergeDelegation(existing: DelegationLive | undefined, incoming: DelegationLive): DelegationLive {
  if (!existing) return incoming;
  const steps = incoming.steps.length >= existing.steps.length ? incoming.steps : existing.steps;
  const tokensFinal = incoming.tokensFinal || existing.tokensFinal;
  return {
    ...existing,
    ...incoming,
    callId: incoming.callId || existing.callId,
    role: incoming.role || existing.role,
    title: incoming.title || existing.title,
    goal: incoming.goal || existing.goal,
    tools: incoming.tools.length ? incoming.tools : existing.tools,
    status: incoming.status || existing.status,
    elapsedMs: Math.max(existing.elapsedMs, incoming.elapsedMs),
    tokensEstimated: Math.max(existing.tokensEstimated, incoming.tokensEstimated),
    tokensInput: tokensFinal ? incoming.tokensInput || existing.tokensInput : existing.tokensInput,
    tokensOutput: tokensFinal ? incoming.tokensOutput || existing.tokensOutput : existing.tokensOutput,
    tokensFinal,
    steps,
    resultSummary: incoming.resultSummary || existing.resultSummary,
    error: incoming.error || existing.error,
    updatedAt: incoming.updatedAt || existing.updatedAt,
  };
}

function mergePersistedDelegations(
  current: Record<string, DelegationLive>,
  records: DelegationRecord[] | undefined,
): Record<string, DelegationLive> {
  const next = { ...current };
  for (const record of records || []) {
    if (!record || !record.task_id) continue;
    const key = String(record.task_id);
    next[key] = mergeDelegation(next[key], liveDelegationFromRecord(record));
  }
  return next;
}

function activeProfileOf(settings: Settings | null): ModelProfile | undefined {
  const models = settings?.models || [];
  return models.find((item) => item.id === settings?.active_model_id) || models[0];
}

export interface AppStore {
  ready: boolean;
  initError: string;
  windowType: 'welcome' | 'main';
  hostUrl: string;
  appVersion: string;

  settings: Settings | null;
  workspace: string;
  session: SessionState | null;
  sessions: SessionSummary[];
  workspaceSessions: WorkspaceSessionGroup[];
  warnings: string[];
  memory: string;
  context: ContextInfo | null;
  commands: CommandInfo[];
  permissionLabels: Record<string, string>;

  /** 最近一次应用的 Host 模型 revision（与 SSE model_changed 的 revision 对齐） */
  revision: number;
  modelStatus: ModelStatus | null;

  notices: Notice[];
  live: LiveTurn | null;
  queuedMessages: QueuedMessage[];
  delegations: Record<string, DelegationLive>;
  approval: ApprovalRequest | null;
  settingsOpen: boolean;
  settingsTab: SettingsTab;
  aboutOpen: boolean;
  confirmDialog: ConfirmRequest | null;
  statusMessage: string;

  init(): Promise<void>;
  connectEvents(): void;
  handleEvent(event: EngineEvent | ModelChangeEvent): void;
  resyncModel(): Promise<void>;
  addNotice(tone: Notice['tone'], text: string): void;
  setStatus(message: string): void;
  applyWorkspacePayload(payload: WorkspacePayload): void;

  openWorkspace(path: string): Promise<void>;
  chooseWorkspace(): Promise<void>;
  newSession(): Promise<void>;
  newSessionInWorkspace(workspace: string): Promise<void>;
  selectSession(id: string): Promise<void>;
  openSessionInWorkspace(workspace: string, sessionId: string): Promise<void>;
  confirmDeleteSession(id: string, workspace?: string): void;
  confirmClearSession(): void;
  clearSession(id?: string): Promise<void>;

  sendMessage(text: string): Promise<void>;
  stopTurn(): Promise<void>;
  resolveApproval(decision: 'allow' | 'deny' | 'always_allow' | 'cancelled'): Promise<void>;
  runCommand(name: string): Promise<void>;

  saveSettings(changes: Partial<Settings>): Promise<Settings>;
  changeModel(name: string): Promise<void>;
  selectModelProfile(id: string): Promise<void>;
  changeReasoningLevel(level: ReasoningEffort): Promise<void>;
  changePermissionMode(mode: ApprovalMode): Promise<void>;
  saveMemory(content: string): Promise<void>;
  openSettings(tab?: SettingsTab): void;
  closeSettings(): void;
  setSettingsTab(tab: SettingsTab): void;
  setAboutOpen(open: boolean): void;
  closeConfirm(): void;
  confirmAccept(): Promise<void>;

  welcomeSaveKey(apiKey: string): Promise<void>;
  welcomeSkip(): Promise<void>;
}

function runningFrom(store: AppStore): boolean {
  return Boolean((store.live && store.live.running) || store.modelStatus?.running);
}

export const useApp = create<AppStore>((set, get) => ({
  ready: false,
  initError: '',
  windowType: 'main',
  hostUrl: '',
  appVersion: '',

  settings: null,
  workspace: '',
  session: null,
  sessions: [],
  workspaceSessions: [],
  warnings: [],
  memory: '',
  context: null,
  commands: [],
  permissionLabels: { ask: '每次询问', workspace: '工作区内修改', auto: '全部自动允许' },

  revision: 0,
  modelStatus: null,

  notices: [],
  live: null,
  queuedMessages: [],
  delegations: {},
  approval: null,
  settingsOpen: false,
  settingsTab: 'settings',
  aboutOpen: false,
  confirmDialog: null,
  statusMessage: '就绪',

  async init() {
    try {
      const info = await window.tinycoder.getWindowInfo();
      setBaseUrl(info.hostUrl);
      set({ windowType: info.windowType, hostUrl: info.hostUrl, appVersion: info.appVersion });
      if (info.windowType === 'welcome') {
        set({ ready: true });
        return;
      }
      const boot = await getJson<Bootstrap>('/api/bootstrap');
      set({
        ...applyModelChanges(get(), bootstrapChanges(boot)),
        revision: typeof boot.revision === 'number' ? boot.revision : 0,
        delegations: recordsToDelegationMap(boot.session?.delegations),
        commands: boot.commands,
        permissionLabels: boot.permission_labels,
        appVersion: boot.app_version || info.appVersion,
        statusMessage: boot.workspace ? '就绪' : '请先选择工作区',
        ready: true,
      });
      get().connectEvents();
    } catch (error) {
      set({ initError: errorText(error), windowType: 'main', ready: true });
    }
  },

  connectEvents() {
    if (eventSource) return;
    eventSource = new EventSource(`${get().hostUrl}/api/events`);
    eventSource.onmessage = (message) => {
      try {
        const event = JSON.parse(message.data) as EngineEvent | ModelChangeEvent;
        if (event && typeof event.type === 'string') get().handleEvent(event);
      } catch {
        // 忽略无法解析的 SSE 帧
      }
    };
    eventSource.onopen = () => {
      // 首次连接与重连都拉一次 bootstrap 对账：堵住初始化与订阅之间的漏帧/竞态
      void get().resyncModel();
    };
  },

  async resyncModel() {
    if (!get().hostUrl) return;
    try {
      const boot = await getJson<Bootstrap>('/api/bootstrap');
      const state = get();
      const incoming = typeof boot.revision === 'number' ? boot.revision : -1;
      if (incoming <= state.revision) return;
      const sameSession = Boolean(state.session && boot.session && state.session.id === boot.session.id);
      const delegations = sameSession
        ? mergePersistedDelegations(state.delegations, boot.session?.delegations)
        : recordsToDelegationMap(boot.session?.delegations);
      set({
        ...applyModelChanges(state, bootstrapChanges(boot)),
        revision: incoming,
        delegations,
      });
    } catch {
      // 重同步失败不阻塞：下一次事件或重连会再试
    }
  },

  setStatus(message) {
    set({ statusMessage: message });
  },

  addNotice(tone, text) {
    noticeSeq += 1;
    const notice: Notice = { id: `notice-${noticeSeq}`, tone, text };
    set({ notices: [...get().notices, notice] });
  },

  applyWorkspacePayload(payload) {
    const state = get();
    const changes: ModelChanges = {
      workspace: payload.workspace,
      session: payload.session,
      sessions: payload.sessions,
      workspace_sessions: payload.workspace_sessions ?? [],
      warnings: payload.warnings || [],
      memory: payload.memory ?? '',
      context: payload.context ?? null,
      ...(payload.settings ? { settings: payload.settings } : {}),
      ...(payload.status ? { status: payload.status } : {}),
    };
    const incoming = typeof payload.revision === 'number' ? payload.revision : null;
    const decision = incoming === null ? 'apply' : revisionDecision(state.revision, incoming);
    set({
      ...(decision === 'apply' ? applyModelChanges(state, changes) : {}),
      ...(decision === 'apply' && incoming !== null ? { revision: incoming } : {}),
      ...(decision === 'apply'
        ? { delegations: recordsToDelegationMap(payload.session?.delegations) }
        : {}),
      notices: [],
      live: null,
      queuedMessages: [],
      approval: null,
      statusMessage: payload.workspace ? '就绪' : '请先选择工作区',
    });
    if (decision === 'resync') void state.resyncModel();
  },

  handleEvent(event) {
    const state = get();
    if (event.type === 'model_changed') {
      const modelEvent = event as ModelChangeEvent;
      const decision = revisionDecision(state.revision, modelEvent.revision);
      if (decision === 'ignore') return;
      if (decision === 'resync') {
        void state.resyncModel();
        return;
      }
      const previousSessionId = state.session?.id || '';
      const nextSessionId = modelEvent.changes.session?.id || '';
      const switchedSession = Boolean(previousSessionId && nextSessionId && nextSessionId !== previousSessionId);
      let nextDelegations = state.delegations;
      if (switchedSession) {
        nextDelegations = recordsToDelegationMap(modelEvent.changes.session?.delegations);
      } else if (modelEvent.changes.session?.delegations) {
        nextDelegations = mergePersistedDelegations(state.delegations, modelEvent.changes.session.delegations);
      }
      set({
        ...applyModelChanges(state, modelEvent.changes),
        revision: modelEvent.revision,
        ...(switchedSession ? { live: null, queuedMessages: [], approval: null } : {}),
        delegations: nextDelegations,
      });
      return;
    }

    const turnEvent = event as EngineEvent;
    if (turnEvent.type === 'turn_started') {
      const payload = turnEvent.payload || {};
      const turnId = turnEvent.turn_id || '';
      const reason = String(payload.reason || 'user_message');
      const messageId = String(payload.message_id || '');
      const queued = messageId ? state.queuedMessages.find((item) => item.id === messageId) : undefined;
      const items: LiveItem[] = [];
      if (reason === 'user_message' && queued?.text) {
        items.push({ kind: 'user', id: `live-user-${turnId}`, text: queued.text });
      }
      items.push({ kind: 'assistant', id: `live-ai-${turnId}`, text: '', streaming: true });
      set({
        live: {
          turnId,
          running: true,
          items,
          ...(messageId ? { messageId } : {}),
          reason,
        },
        queuedMessages: messageId ? state.queuedMessages.filter((item) => item.id !== messageId) : state.queuedMessages,
        statusMessage: reason === 'delegation_notification' ? '子Agent 返回，正在汇总…' : '运行中…',
      });
      if (turnId) {
        const pending = orphanEvents.filter((queuedEvent) => queuedEvent.turn_id === turnId);
        orphanEvents = orphanEvents.filter((queuedEvent) => queuedEvent.turn_id !== turnId);
        for (const queuedEvent of pending) get().handleEvent(queuedEvent);
      }
      return;
    }
    // 后台子Agent的审批请求/委派事件不依赖主轮次是否在运行，必须在 live 门禁之前处理
    if (turnEvent.type === 'ApprovalRequested') {
      const payload = turnEvent.payload || {};
      set({
        approval: {
          request_id: String(payload.request_id || ''),
          name: String(payload.name || ''),
          args: (payload.args as Record<string, unknown>) || {},
          preview: String(payload.preview || ''),
          turn_id: turnEvent.turn_id,
          task_id: String(payload.task_id || ''),
        },
      });
      return;
    }
    if (turnEvent.type === 'DelegationCreated') {
      const payload = turnEvent.payload || {};
      const taskId = String(payload.task_id || turnEvent.turn_id || '');
      if (!taskId) return;
      const existing = state.delegations[taskId];
      const createdAt = String(payload.created_at || '');
      const incoming: DelegationLive = {
        taskId,
        callId: String(payload.call_id || existing?.callId || ''),
        mode: String(payload.mode || existing?.mode || 'async'),
        role: String(payload.role || existing?.role || ''),
        title: String(payload.title || existing?.title || ''),
        goal: String(payload.goal || existing?.goal || ''),
        tools: Array.isArray(payload.tools) ? payload.tools.map(String) : existing?.tools || [],
        status: String(payload.status || existing?.status || 'queued'),
        elapsedMs: existing?.elapsedMs || 0,
        tokensEstimated: existing?.tokensEstimated || 0,
        tokensInput: existing?.tokensInput || 0,
        tokensOutput: existing?.tokensOutput || 0,
        tokensFinal: existing?.tokensFinal || false,
        steps: existing?.steps || [],
        resultSummary: existing?.resultSummary || '',
        error: existing?.error || '',
        createdAt: createdAt || existing?.createdAt || '',
        updatedAt: createdAt || existing?.updatedAt || '',
      };
      const merged = mergeDelegation(existing, incoming);
      const delegations = { ...state.delegations, [taskId]: merged };
      set({
        delegations,
        ...(state.live ? { live: { ...state.live, items: syncLiveDelegation(state.live.items, merged) } } : {}),
      });
      return;
    }
    if (turnEvent.type === 'DelegationUpdated') {
      const payload = turnEvent.payload || {};
      const taskId = String(payload.task_id || turnEvent.turn_id || '');
      if (!taskId) return;
      const existing = state.delegations[taskId];
      const base: DelegationLive =
        existing ||
        {
          taskId,
          callId: '',
          mode: 'async',
          role: '',
          title: '',
          goal: '',
          tools: [],
          status: 'queued',
          elapsedMs: 0,
          tokensEstimated: 0,
          tokensInput: 0,
          tokensOutput: 0,
          tokensFinal: false,
          steps: [],
          resultSummary: '',
          error: '',
          createdAt: '',
          updatedAt: '',
        };
      const merged = mergeDelegation(existing, {
        ...base,
        role: String(payload.role || base.role),
        title: String(payload.title || base.title),
        status: String(payload.status || base.status),
        updatedAt: new Date().toISOString(),
      });
      const delegations = { ...state.delegations, [taskId]: merged };
      set({
        delegations,
        ...(state.live ? { live: { ...state.live, items: syncLiveDelegation(state.live.items, merged) } } : {}),
      });
      return;
    }
    if (turnEvent.type === 'DelegationProgress') {
      const payload = turnEvent.payload || {};
      const taskId = String(payload.task_id || turnEvent.turn_id || '');
      if (!taskId) return;
      const existing = state.delegations[taskId];
      const base: DelegationLive =
        existing ||
        {
          taskId,
          callId: '',
          mode: 'async',
          role: '',
          title: '',
          goal: '',
          tools: [],
          status: 'running',
          elapsedMs: 0,
          tokensEstimated: 0,
          tokensInput: 0,
          tokensOutput: 0,
          tokensFinal: false,
          steps: [],
          resultSummary: '',
          error: '',
          createdAt: '',
          updatedAt: '',
        };
      const merged = mergeDelegation(existing, {
        ...base,
        role: String(payload.role || base.role),
        title: String(payload.title || base.title),
        status: String(payload.status || base.status),
        elapsedMs: Math.max(base.elapsedMs, Number(payload.elapsed_ms || 0)),
        tokensEstimated: Math.max(base.tokensEstimated, Number(payload.tokens_estimated || 0)),
        tokensInput: Number(payload.tokens_input ?? base.tokensInput ?? 0),
        tokensOutput: Number(payload.tokens_output ?? base.tokensOutput ?? 0),
        tokensFinal: Boolean(payload.tokens_final),
        updatedAt: new Date().toISOString(),
      });
      const delegations = { ...state.delegations, [taskId]: merged };
      set({
        delegations,
        ...(state.live ? { live: { ...state.live, items: syncLiveDelegation(state.live.items, merged) } } : {}),
      });
      return;
    }
    if (turnEvent.type === 'DelegationFinished') {
      const payload = turnEvent.payload || {};
      const taskId = String(payload.task_id || turnEvent.turn_id || '');
      const existing = taskId ? state.delegations[taskId] : undefined;
      let delegations = state.delegations;
      let live = state.live;
      if (taskId) {
        const base: DelegationLive =
          existing ||
          {
            taskId,
            callId: '',
            mode: 'async',
            role: '',
            title: '',
            goal: '',
            tools: [],
            status: 'running',
            elapsedMs: 0,
            tokensEstimated: 0,
            tokensInput: 0,
            tokensOutput: 0,
            tokensFinal: false,
            steps: [],
            resultSummary: '',
            error: '',
            createdAt: '',
            updatedAt: '',
          };
        const merged = mergeDelegation(existing, {
          ...base,
          role: String(payload.role || base.role),
          title: String(payload.title || base.title),
          status: String(payload.status || base.status),
          resultSummary: String(payload.result_summary || base.resultSummary || ''),
          error: String(payload.error || ''),
          elapsedMs: Math.max(base.elapsedMs, Number(payload.elapsed_ms || 0)),
          tokensEstimated: Math.max(base.tokensEstimated, Number(payload.tokens_estimated || 0)),
          tokensInput: Number(payload.tokens_input ?? base.tokensInput ?? 0),
          tokensOutput: Number(payload.tokens_output ?? base.tokensOutput ?? 0),
          tokensFinal: Boolean(payload.tokens_final),
          updatedAt: new Date().toISOString(),
        });
        delegations = { ...state.delegations, [taskId]: merged };
        if (state.live) live = { ...state.live, items: syncLiveDelegation(state.live.items, merged) };
      }
      const clearApproval = Boolean(state.approval && taskId && state.approval.task_id === taskId);
      set({
        delegations,
        ...(live ? { live } : {}),
        ...(clearApproval ? { approval: null } : {}),
      });
      return;
    }
    if (turnEvent.type === 'turn_finished') {
      const payload = turnEvent.payload || {};
      const isLiveTurn = Boolean(state.live && state.live.turnId === turnEvent.turn_id);
      const cancelled = Boolean(payload.cancelled);
      let stoppedLive: LiveTurn | null = null;
      if (isLiveTurn && state.live) {
        if (cancelled) {
          stoppedLive = {
            turnId: state.live.turnId,
            running: false,
            stopped: true,
            items: state.live.items.map((item): LiveItem => {
              if (item.kind === 'tool' && item.status === 'running') return { ...item, status: 'done' };
              if (item.kind === 'assistant') return { ...item, streaming: false };
              return item;
            }),
          };
        }
      } else if (state.live && !isLiveTurn) {
        // 另一个（陈旧）轮次的结束事件：不覆盖当前状态
        return;
      }
      const changes: ModelChanges = {
        status: {
          running: false,
          turn_id: '',
          session_id: payload.state?.id ?? state.session?.id ?? '',
        },
      };
      if (payload.state !== undefined) changes.session = payload.state;
      if (payload.sessions !== undefined) changes.sessions = payload.sessions;
      if (payload.warnings !== undefined) changes.warnings = payload.warnings;
      if (payload.context !== undefined) changes.context = payload.context;
      const hasRevision = typeof payload.revision === 'number';
      const decision = hasRevision
        ? payload.revision === state.revision
          ? 'ignore'
          : revisionDecision(state.revision, payload.revision)
        : 'apply';
      const mergedDelegations = payload.state
        ? mergePersistedDelegations(state.delegations, payload.state.delegations)
        : state.delegations;
      set({
        ...(decision === 'apply' ? applyModelChanges(state, changes) : {}),
        ...(decision === 'apply' && hasRevision ? { revision: payload.revision } : {}),
        delegations: mergedDelegations,
        live: stoppedLive,
        // 主轮次结束只清主轮次自己的审批，不能清掉后台子Agent的审批弹窗
        approval: state.approval && state.approval.task_id ? state.approval : null,
        statusMessage: payload.error ? `运行出错：${payload.error}` : '就绪',
      });
      if (decision === 'resync') void state.resyncModel();
      if (payload.error) {
        const already = get().notices.some((notice) => notice.text.includes(String(payload.error)));
        if (!already) get().addNotice('error', `Error: ${payload.error}`);
      }
      return;
    }

    // 子Agent 的工具/流式事件按 task_id 归属到委派卡片，不进入主轮次 live 门禁
    const subPayload = turnEvent.payload || {};
    const subTaskId = String(subPayload.task_id || '');
    const delegationKey = state.delegations[subTaskId]
      ? subTaskId
      : state.delegations[turnEvent.turn_id]
        ? turnEvent.turn_id
        : '';
    if (
      delegationKey &&
      (turnEvent.type === 'ToolStarted' ||
        turnEvent.type === 'ToolFinished' ||
        turnEvent.type === 'Token' ||
        turnEvent.type === 'MessageComplete')
    ) {
      const current = state.delegations[delegationKey];
      let updated = current;
      if (turnEvent.type === 'ToolStarted') {
        const step: DelegationStep = {
          call_id: String(subPayload.call_id || ''),
          name: String(subPayload.name || ''),
          args_summary: argsSummary((subPayload.args as Record<string, unknown>) || {}),
          status: 'running',
          elapsed_ms: 0,
          ok: true,
          denied: false,
        };
        updated = { ...current, steps: [...current.steps, step], updatedAt: new Date().toISOString() };
      } else if (turnEvent.type === 'ToolFinished') {
        const callId = String(subPayload.call_id || '');
        let found = -1;
        for (let i = current.steps.length - 1; i >= 0; i--) {
          if (current.steps[i].call_id === callId && current.steps[i].status === 'running') {
            found = i;
            break;
          }
        }
        const steps = [...current.steps];
        const finished: DelegationStep = {
          call_id: callId,
          name: String(subPayload.name || (found >= 0 ? steps[found].name : '')),
          args_summary: found >= 0 ? steps[found].args_summary : '',
          status: 'done',
          elapsed_ms: Number(subPayload.elapsed_ms || 0),
          ok: Boolean(subPayload.ok),
          denied: Boolean(subPayload.denied),
        };
        if (found >= 0) steps[found] = finished;
        else steps.push(finished);
        updated = { ...current, steps, updatedAt: new Date().toISOString() };
      } else if (turnEvent.type === 'Token') {
        const text = String(subPayload.text || '');
        let cjk = 0;
        for (const ch of text) if (/[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]/.test(ch)) cjk += 1;
        const rough = Math.ceil(cjk + (text.length - cjk) * 0.25);
        updated = {
          ...current,
          tokensEstimated: current.tokensEstimated + rough,
          updatedAt: new Date().toISOString(),
        };
      }
      const delegations = { ...state.delegations, [delegationKey]: updated };
      const live = state.live ? { ...state.live, items: syncLiveDelegation(state.live.items, updated) } : state.live;
      set({ delegations, ...(live ? { live } : {}) });
      return;
    }

    if (!state.live) {
      orphanEvents.push(turnEvent);
      if (orphanEvents.length > 500) orphanEvents.shift();
      return;
    }
    if (turnEvent.turn_id && turnEvent.turn_id !== state.live.turnId) {
      orphanEvents.push(turnEvent);
      if (orphanEvents.length > 500) orphanEvents.shift();
      return;
    }

    const payload = turnEvent.payload || {};
    if (
      turnEvent.type === 'Token' ||
      turnEvent.type === 'MessageComplete' ||
      turnEvent.type === 'ToolStarted' ||
      turnEvent.type === 'ToolFinished'
    ) {
      const items = applyLiveEvent(state.live.items, turnEvent);
      set({ live: { ...state.live, items } });
      const notice = noticeFromEvent(turnEvent);
      if (notice) get().addNotice(notice.tone, notice.text);
      return;
    }
    if (
      turnEvent.type === 'CompactionNotice' ||
      turnEvent.type === 'SummaryFailed' ||
      turnEvent.type === 'ErrorEvent' ||
      turnEvent.type === 'MaxTurnsReached'
    ) {
      const notice = noticeFromEvent(turnEvent);
      if (notice) get().addNotice(notice.tone, notice.text);
      return;
    }
  },

  async openWorkspace(path) {
    if (runningFrom(get())) return;
    try {
      const payload = await postJson<WorkspacePayload>('/api/workspaces/open', { path });
      get().applyWorkspacePayload(payload);
    } catch (error) {
      get().addNotice('error', `无法打开工作区：${errorText(error)}`);
      set({ statusMessage: `无法打开工作区：${errorText(error)}` });
    }
  },

  async chooseWorkspace() {
    if (runningFrom(get())) return;
    const folder = await window.tinycoder.pickFolder();
    if (folder) await get().openWorkspace(folder);
  },

  async newSession() {
    if (runningFrom(get()) || !get().workspace) return;
    try {
      const payload = await postJson<WorkspacePayload>('/api/sessions');
      get().applyWorkspacePayload(payload);
    } catch (error) {
      get().addNotice('error', `无法新建会话：${errorText(error)}`);
    }
  },

  async newSessionInWorkspace(workspace) {
    if (runningFrom(get()) || !workspace) return;
    try {
      const payload = await postJson<WorkspacePayload>('/api/sessions', { workspace });
      get().applyWorkspacePayload(payload);
    } catch (error) {
      get().addNotice('error', `无法新建会话：${errorText(error)}`);
    }
  },

  async selectSession(id) {
    if (runningFrom(get()) || !get().workspace) return;
    if (get().session?.id === id) return;
    try {
      const payload = await getJson<WorkspacePayload>(`/api/sessions/${sessionEncoding(id)}`);
      get().applyWorkspacePayload(payload);
    } catch (error) {
      get().addNotice('error', `无法打开会话：${errorText(error)}`);
    }
  },

  async openSessionInWorkspace(workspace, sessionId) {
    if (runningFrom(get()) || !workspace || !sessionId) return;
    if (workspace !== get().workspace) {
      try {
        const payload = await postJson<WorkspacePayload>('/api/workspaces/open', {
          path: workspace,
          session_id: sessionId,
        });
        get().applyWorkspacePayload(payload);
      } catch (error) {
        get().addNotice('error', `无法打开会话：${errorText(error)}`);
      }
      return;
    }
    await get().selectSession(sessionId);
  },

  confirmDeleteSession(id, workspace) {
    if (runningFrom(get())) return;
    const state = get();
    const group = workspace
      ? state.workspaceSessions.find((item) => item.workspace === workspace)
      : state.workspaceSessions.find((item) => item.sessions.some((s) => s.id === id));
    const fromTree = group?.sessions.find((item) => item.id === id);
    const current = state.session;
    const title =
      fromTree?.title ||
      (current && current.id === id ? current.title : '') ||
      '新会话';
    const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : '';
    set({
      confirmDialog: {
        title: '删除会话',
        message: `删除会话「${title}」？\n只删除会话记录，不影响工作区文件和记忆库。`,
        confirmLabel: '删除',
        onConfirm: async () => {
          try {
            const payload = await deleteJson<WorkspacePayload>(
              `/api/sessions/${sessionEncoding(id)}${query}`,
            );
            get().applyWorkspacePayload(payload);
          } catch (error) {
            get().addNotice('error', `无法删除会话：${errorText(error)}`);
          }
        },
      },
    });
  },

  confirmClearSession() {
    if (runningFrom(get())) return;
    if (!get().session) return;
    set({
      confirmDialog: {
        title: '清空当前会话',
        message: '清空当前会话的消息、摘要与任务计划？\n记忆库保持不变。',
        confirmLabel: '清空',
        onConfirm: async () => {
          await get().clearSession();
          get().addNotice('info', '会话已清空（记忆库保持不变）');
        },
      },
    });
  },

  async clearSession(id) {
    if (runningFrom(get())) return;
    const target = id || get().session?.id;
    if (!target) return;
    try {
      const payload = await postJson<WorkspacePayload>(`/api/sessions/${sessionEncoding(target)}/clear`);
      get().applyWorkspacePayload(payload);
    } catch (error) {
      get().addNotice('error', `无法清空会话：${errorText(error)}`);
    }
  },

  async sendMessage(text) {
    const trimmed = (text || '').trim();
    if (!trimmed) return;
    const state = get();
    if (!state.settings || !state.workspace || !state.session) {
      set({ statusMessage: '请先选择工作区' });
      return;
    }
    const command = isCompleteCommand(trimmed, state.commands);
    if (command) {
      await get().runCommand(command.name);
      return;
    }
    if (!state.settings.has_api_key) {
      get().addNotice('warn', '尚未配置 API Key：请点击左下角设置（齿轮）填写 API Key 后再发送');
      set({ statusMessage: '缺少 API Key，未启动运行' });
      return;
    }
    try {
      const response = await postJson<{ session_id: string; message_id: string; queued: boolean }>('/api/turns', {
        text: trimmed,
        session_id: state.session.id,
      });
      const current = get();
      const live = current.live;
      if (live && live.messageId === response.message_id) {
        // turn_started 比 HTTP 应答先到：把用户气泡补到已开始的激活里
        const hasUser = live.items.some((item) => item.kind === 'user');
        set({
          live: hasUser
            ? live
            : {
                ...live,
                items: [{ kind: 'user', id: `live-user-${live.turnId}`, text: trimmed }, ...live.items],
              },
          approval: null,
          statusMessage: '运行中…',
        });
        return;
      }
      if (current.queuedMessages.some((item) => item.id === response.message_id)) return;
      set({
        queuedMessages: [...current.queuedMessages, { id: response.message_id, text: trimmed }],
        statusMessage: response.queued ? '已排队，等待当前激活结束' : '已提交',
      });
    } catch (error) {
      get().addNotice('error', `无法发送消息：${errorText(error)}`);
      set({ statusMessage: `无法发送消息：${errorText(error)}` });
    }
  },

  async stopTurn() {
    const state = get();
    if (!state.live || !state.live.running) return;
    const turnId = state.live.turnId;
    if (state.approval && !state.approval.task_id) {
      const approval = state.approval;
      set({ approval: null });
      try {
        await postJson(`/api/approvals/${encodeURIComponent(approval.request_id)}`, { decision: 'cancelled' });
      } catch {
        // 忽略：取消轮次本身也会解除挂起审批
      }
    }
    try {
      await postJson(`/api/turns/${turnId}/cancel`);
      set({ statusMessage: '正在停止…' });
    } catch (error) {
      get().addNotice('error', `取消失败：${errorText(error)}`);
    }
  },

  async resolveApproval(decision) {
    const approval = get().approval;
    if (!approval) return;
    set({ approval: null });
    try {
      await postJson(`/api/approvals/${encodeURIComponent(approval.request_id)}`, { decision });
    } catch (error) {
      get().addNotice('error', `审批提交失败：${errorText(error)}`);
    }
  },

  async runCommand(name) {
    const state = get();
    try {
      const result = await postJson<{ kind: string; text?: string; tone?: Notice['tone']; tab?: SettingsTab }>(
        '/api/commands/run',
        { name, session_id: state.session?.id },
      );
      if (result.kind === 'notice') {
        get().addNotice(result.tone || 'info', result.text || '');
      } else if (result.kind === 'open_tab') {
        get().openSettings(result.tab || 'settings');
      } else if (result.kind === 'clear') {
        set({
          confirmDialog: {
            title: '清空当前会话',
            message: '清空当前会话的消息、摘要与任务计划？\n记忆库保持不变。',
            confirmLabel: '清空',
            onConfirm: async () => {
              await get().clearSession();
              get().addNotice('info', '会话已清空（记忆库保持不变）');
            },
          },
        });
      }
    } catch (error) {
      get().addNotice('error', `命令执行失败：${errorText(error)}`);
    }
  },

  async saveSettings(changes) {
    const result = await putJson<{ settings: Settings; revision?: number }>('/api/settings', changes);
    const state = get();
    const incoming = typeof result.revision === 'number' ? result.revision : null;
    // 响应里的 revision 未被 SSE 的 model_changed 应用过时，先乐观写入该切片；
    // revision 仍由紧随其后的 model_changed 帧（或重同步）推进，避免用局部响应跳过完整帧
    if (incoming === null || state.revision < incoming) {
      set(applyModelChanges(state, { settings: result.settings }));
    }
    return result.settings;
  },

  async changeModel(name) {
    const trimmed = (name || '').trim();
    if (!trimmed) return;
    if (get().settings?.model_name === trimmed) return;
    try {
      await get().saveSettings({ model_name: trimmed });
      set({ statusMessage: `模型已切换为 ${trimmed}（下一次运行生效）` });
    } catch (error) {
      get().addNotice('error', `模型切换失败：${errorText(error)}`);
    }
  },

  async selectModelProfile(id) {
    const settings = get().settings;
    if (!settings || settings.active_model_id === id) return;
    const profile = (settings.models || []).find((item) => item.id === id);
    if (!profile) return;
    try {
      await get().saveSettings({ active_model_id: id });
      set({ statusMessage: `模型已切换为 ${profile.model_name}（下一次运行生效）` });
    } catch (error) {
      get().addNotice('error', `模型切换失败：${errorText(error)}`);
    }
  },

  async changeReasoningLevel(level) {
    const settings = get().settings;
    const active = activeProfileOf(settings);
    if (!settings || !active || active.reasoning_effort === level) return;
    const models = (settings.models || []).map((item) =>
      item.id === active.id ? { ...item, reasoning_effort: level } : item,
    );
    const labels: Record<ReasoningEffort, string> = { default: '默认', low: '低', medium: '中', high: '高' };
    try {
      await get().saveSettings({ models, active_model_id: active.id });
      set({ statusMessage: `推理强度：${labels[level]}（下一次运行生效）` });
    } catch (error) {
      get().addNotice('error', `推理强度保存失败：${errorText(error)}`);
    }
  },

  async changePermissionMode(mode) {
    if (get().settings?.approval_mode === mode) return;
    try {
      await get().saveSettings({ approval_mode: mode });
      const label = get().permissionLabels[mode] || mode;
      set({ statusMessage: `权限模式：${label}` });
    } catch (error) {
      get().addNotice('error', `权限模式保存失败：${errorText(error)}`);
    }
  },

  async saveMemory(content) {
    try {
      const result = await putJson<{ content: string; revision?: number }>('/api/memory', { content });
      const state = get();
      const incoming = typeof result.revision === 'number' ? result.revision : null;
      const patch = incoming === null || state.revision < incoming ? applyModelChanges(state, { memory: result.content }) : {};
      set({ ...patch, statusMessage: '记忆库已保存' });
    } catch (error) {
      get().addNotice('error', `记忆库保存失败：${errorText(error)}`);
      throw error;
    }
  },

  openSettings(tab = 'settings') {
    set({ settingsOpen: true, settingsTab: tab });
  },
  closeSettings() {
    set({ settingsOpen: false });
  },
  setSettingsTab(tab) {
    set({ settingsTab: tab });
  },
  setAboutOpen(open) {
    set({ aboutOpen: open });
  },
  closeConfirm() {
    set({ confirmDialog: null });
  },
  async confirmAccept() {
    const dialog = get().confirmDialog;
    set({ confirmDialog: null });
    if (dialog) await dialog.onConfirm();
  },

  async welcomeSaveKey(apiKey) {
    const trimmed = apiKey.trim();
    if (!trimmed) throw new Error('请输入 API Key');
    await putJson('/api/settings', { api_key: trimmed });
    await window.tinycoder.openMain();
  },
  async welcomeSkip() {
    await window.tinycoder.openMain();
  },
}));

export function themeOption(store: AppStore): ThemeOption {
  return store.windowType === 'welcome' ? 'system' : store.settings?.theme || 'system';
}

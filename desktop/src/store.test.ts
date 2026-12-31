import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Bootstrap, WorkspacePayload } from './types';

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  onmessage: ((message: { data: string }) => void) | null = null;
  onopen: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  emit(event: unknown): void {
    this.onmessage?.({ data: JSON.stringify(event) });
  }

  open(): void {
    this.onopen?.();
  }
}

function makeBootstrap(revision: number, overrides: Partial<Bootstrap> = {}): Bootstrap {
  return {
    app_version: '0.1.0',
    settings: {
      api_key: '',
      api_url: '',
      model_name: 'm',
      search_api_key: '',
      theme: 'system',
      approval_mode: 'ask',
      recent_workspaces: [],
      last_workspace: '',
      has_api_key: false,
    },
    workspace: 'F:\\ws',
    session: null,
    sessions: [],
    warnings: [],
    memory: '',
    context: null,
    commands: [],
    permission_labels: { ask: '每次询问' },
    host_running: false,
    status: { running: false, turn_id: '', session_id: '' },
    revision,
    ...overrides,
  };
}

let currentBootstrap: Bootstrap;
let fetchMock: ReturnType<typeof vi.fn>;

function flush(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

async function loadStore() {
  const mod = await import('./store');
  return mod.useApp;
}

beforeEach(() => {
  vi.resetModules();
  FakeEventSource.instances = [];
  currentBootstrap = makeBootstrap(1);
  fetchMock = vi.fn(async (url: string) => {
    const target = String(url);
    if (target === 'http://host/api/bootstrap') {
      return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(currentBootstrap)) };
    }
    throw new Error(`unexpected fetch: ${target}`);
  });
  const globals = globalThis as unknown as {
    window: unknown;
    EventSource: unknown;
    fetch: unknown;
  };
  globals.window = {
    tinycoder: {
      getWindowInfo: async () => ({
        hostUrl: 'http://host',
        appVersion: '0.1.0',
        platform: 'win32',
        windowType: 'main',
      }),
    },
  };
  globals.EventSource = FakeEventSource;
  globals.fetch = fetchMock;
});

describe('store model sync', () => {
  it('applies model_changed patches and ignores stale revisions', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    expect(useApp.getState().revision).toBe(1);

    const source = FakeEventSource.instances[0];
    expect(source.url).toBe('http://host/api/events');

    source.emit({
      type: 'model_changed',
      revision: 2,
      changes: {
        memory: 'fresh',
        session: { id: 's1', title: '会话一', todos: [{ name: 'x', description: '', status: '未完成' }] },
      },
    });
    expect(useApp.getState().revision).toBe(2);
    expect(useApp.getState().memory).toBe('fresh');
    expect(useApp.getState().session?.id).toBe('s1');
    expect(useApp.getState().session?.messages).toEqual([]);
    expect(useApp.getState().session?.todos[0].name).toBe('x');

    source.emit({ type: 'model_changed', revision: 2, changes: { memory: 'duplicate' } });
    source.emit({ type: 'model_changed', revision: 1, changes: { memory: 'older' } });
    expect(useApp.getState().memory).toBe('fresh');
    expect(useApp.getState().revision).toBe(2);
  });

  it('resyncs via bootstrap on a revision gap', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    const source = FakeEventSource.instances[0];

    currentBootstrap = makeBootstrap(5, { memory: 'reconciled' });
    source.emit({ type: 'model_changed', revision: 5, changes: { memory: 'partial' } });
    // 缺口不直接应用，而是触发 bootstrap 重同步
    expect(useApp.getState().memory).toBe('');
    await flush();
    expect(useApp.getState().revision).toBe(5);
    expect(useApp.getState().memory).toBe('reconciled');
  });

  it('reconciles via bootstrap on every SSE open, including reconnect', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    const source = FakeEventSource.instances[0];
    const callsAfterInit = fetchMock.mock.calls.length;

    // 首次连接 open：bootstrap revision 没变，不覆盖本地状态
    source.open();
    await flush();
    expect(fetchMock.mock.calls.length).toBe(callsAfterInit + 1);
    expect(useApp.getState().revision).toBe(1);

    // 断线期间 Host 前进到 revision 3；重连 open 时对账
    currentBootstrap = makeBootstrap(3, { memory: 'after-reconnect', workspace: 'F:\\ws2' });
    source.open();
    await flush();
    expect(useApp.getState().revision).toBe(3);
    expect(useApp.getState().memory).toBe('after-reconnect');
    expect(useApp.getState().workspace).toBe('F:\\ws2');
  });

  it('applies workspace snapshots through the revision guard', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    const source = FakeEventSource.instances[0];
    source.emit({ type: 'model_changed', revision: 2, changes: { memory: 'newer' } });

    const settings = makeBootstrap(0).settings;
    const stale: WorkspacePayload = {
      workspace: 'F:\\ws',
      session: null,
      sessions: [],
      warnings: [],
      memory: 'old-snapshot',
      context: null,
      settings,
      revision: 1,
    };
    useApp.getState().applyWorkspacePayload(stale);
    expect(useApp.getState().memory).toBe('newer');
    expect(useApp.getState().revision).toBe(2);

    const newer: WorkspacePayload = { ...stale, memory: 'snapshot-3', revision: 3 };
    useApp.getState().applyWorkspacePayload(newer);
    expect(useApp.getState().memory).toBe('snapshot-3');
    expect(useApp.getState().revision).toBe(3);
  });

  it('resyncs when a workspace snapshot skips revisions', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    currentBootstrap = makeBootstrap(4, { memory: 'bootstrapped' });

    const settings = makeBootstrap(0).settings;
    useApp.getState().applyWorkspacePayload({
      workspace: 'F:\\ws',
      session: null,
      sessions: [],
      warnings: [],
      memory: 'partial',
      context: null,
      settings,
      revision: 4,
    });
    await flush();
    expect(useApp.getState().revision).toBe(4);
    expect(useApp.getState().memory).toBe('bootstrapped');
  });
});

describe('background sub-agent approvals', () => {
  it('shows a delegation approval without a live main turn and clears it when the delegation is cancelled', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    expect(useApp.getState().live).toBeNull();
    const source = FakeEventSource.instances[0];

    source.emit({
      type: 'ApprovalRequested',
      turn_id: 'task-1',
      seq: 1,
      payload: {
        request_id: 'r-1',
        name: 'write_file',
        args: { file_path: 'a.txt' },
        preview: 'preview',
        task_id: 'task-1',
      },
    });
    expect(useApp.getState().approval?.request_id).toBe('r-1');
    expect(useApp.getState().approval?.task_id).toBe('task-1');
    expect(useApp.getState().approval?.name).toBe('write_file');

    source.emit({
      type: 'DelegationFinished',
      turn_id: 'task-1',
      seq: 2,
      payload: { task_id: 'task-1', role: 'implementer', title: 't', status: 'cancelled', result_summary: '', error: '' },
    });
    expect(useApp.getState().approval).toBeNull();
  });

  it('keeps a background delegation approval when the main turn finishes', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    const source = FakeEventSource.instances[0];
    useApp.setState({
      live: { turnId: 'main-1', running: true, items: [] },
      approval: {
        request_id: 'r-bg',
        name: 'write_file',
        args: {},
        preview: '',
        turn_id: 'task-1',
        task_id: 'task-1',
      },
    });
    source.emit({
      type: 'turn_finished',
      turn_id: 'main-1',
      seq: 2,
      payload: {
        cancelled: false,
        error: '',
        partial: '',
        state: null,
        sessions: [],
        warnings: [],
        context: null,
        revision: useApp.getState().revision,
      },
    });
    expect(useApp.getState().approval?.request_id).toBe('r-bg');
  });

  it('stopping a main turn does not cancel a background delegation approval', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    fetchMock.mockImplementation(async () => ({ ok: true, status: 200, json: async () => ({ cancelling: true }) }));
    useApp.setState({
      live: { turnId: 'main-1', running: true, items: [] },
      approval: {
        request_id: 'r-bg',
        name: 'write_file',
        args: {},
        preview: '',
        turn_id: 'task-1',
        task_id: 'task-1',
      },
    });
    await useApp.getState().stopTurn();
    expect(useApp.getState().approval?.request_id).toBe('r-bg');
    const urls = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(urls.some((url) => url.includes('/api/turns/main-1/cancel'))).toBe(true);
    expect(urls.some((url) => url.includes('/api/approvals/'))).toBe(false);
  });
});


describe('session loop queueing and activation turns', () => {
  const baseSession = {
    id: 's1',
    title: '会话一',
    workspace: 'F:\\ws',
    created_at: '',
    updated_at: '',
    messages: [],
    summary: '',
    todos: [],
    context_snapshots: [],
  };

  function readyState(useApp: Awaited<ReturnType<typeof loadStore>>) {
    const settings = { ...makeBootstrap(0).settings, has_api_key: true };
    useApp.setState({
      settings,
      workspace: 'F:\\ws',
      session: baseSession,
      live: null,
      queuedMessages: [],
    });
  }

  it('queues a message while an activation is running and moves it on turn_started', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    readyState(useApp);
    useApp.setState({ live: { turnId: 't1', running: true, items: [{ kind: 'user', id: 'u1', text: '第一条' }] } });
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).endsWith('/api/turns')) {
        return { ok: true, status: 200, json: async () => ({ session_id: 's1', message_id: 'm2', queued: true }) };
      }
      throw new Error(`unexpected fetch: ${url}`);
    });

    await useApp.getState().sendMessage('第二条');
    expect(useApp.getState().queuedMessages).toEqual([{ id: 'm2', text: '第二条' }]);
    expect(useApp.getState().live?.turnId).toBe('t1');
    const source = FakeEventSource.instances[0];
    const revision = useApp.getState().revision;

    source.emit({
      type: 'turn_started',
      turn_id: 't2',
      seq: 0,
      payload: { session_id: 's1', reason: 'user_message', message_id: 'm2' },
    });
    const state = useApp.getState();
    expect(state.live?.turnId).toBe('t2');
    expect(state.live?.items[0]).toEqual({ kind: 'user', id: 'live-user-t2', text: '第二条' });
    expect(state.live?.items.some((item) => item.kind === 'assistant' && item.streaming)).toBe(true);
    expect(state.queuedMessages).toEqual([]);

    source.emit({ type: 'Token', turn_id: 't2', seq: 1, payload: { text: '回复', message_id: 'a1' } });
    expect(useApp.getState().live?.items.find((item) => item.kind === 'assistant')).toEqual({
      kind: 'assistant',
      id: 'live-ai-t2',
      text: '回复',
      streaming: true,
    });

    source.emit({
      type: 'turn_finished',
      turn_id: 't2',
      seq: 2,
      payload: {
        cancelled: false,
        error: '',
        partial: '',
        state: { ...baseSession, messages: [{ id: 'h2', type: 'human', content: '第二条' }] },
        sessions: [],
        warnings: [],
        context: null,
        revision: revision + 1,
      },
    });
    expect(useApp.getState().live).toBeNull();
    expect(useApp.getState().session?.messages[0].content).toBe('第二条');
  });

  it('streams a notification activation reply without a user bubble', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    readyState(useApp);
    const source = FakeEventSource.instances[0];
    const revision = useApp.getState().revision;

    source.emit({
      type: 'turn_started',
      turn_id: 't-notify',
      seq: 0,
      payload: { session_id: 's1', reason: 'delegation_notification', message_id: '' },
    });
    expect(useApp.getState().live?.reason).toBe('delegation_notification');
    expect(useApp.getState().live?.items.some((item) => item.kind === 'user')).toBe(false);

    source.emit({ type: 'Token', turn_id: 't-notify', seq: 1, payload: { text: '后台结果汇总', message_id: 'a1' } });
    expect(
      useApp.getState().live?.items.find((item) => item.kind === 'assistant' && item.text === '后台结果汇总')
    ).toBeTruthy();

    source.emit({
      type: 'turn_finished',
      turn_id: 't-notify',
      seq: 2,
      payload: {
        cancelled: false,
        error: '',
        partial: '',
        state: {
          ...baseSession,
          messages: [{ id: 'a2', type: 'ai', content: '后台结果汇总' }],
        },
        sessions: [],
        warnings: [],
        context: null,
        revision: revision + 1,
      },
    });
    expect(useApp.getState().live).toBeNull();
    expect(useApp.getState().session?.messages).toHaveLength(1);
    expect(useApp.getState().session?.messages[0].type).toBe('ai');
  });

  it('keeps queued messages when the current activation is stopped', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    readyState(useApp);
    useApp.setState({
      live: {
        turnId: 't1',
        running: true,
        items: [
          { kind: 'user', id: 'u1', text: '第一条' },
          { kind: 'assistant', id: 'a1', text: '部分输出', streaming: true },
        ],
      },
      queuedMessages: [{ id: 'm2', text: '第二条' }],
    });
    fetchMock.mockImplementation(async () => ({ ok: true, status: 200, json: async () => ({ cancelling: true }) }));
    await useApp.getState().stopTurn();
    const urls = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(urls.some((url) => url.includes('/api/turns/t1/cancel'))).toBe(true);
    expect(useApp.getState().queuedMessages).toEqual([{ id: 'm2', text: '第二条' }]);

    const source = FakeEventSource.instances[0];
    source.emit({
      type: 'turn_finished',
      turn_id: 't1',
      seq: 2,
      payload: {
        cancelled: true,
        error: '',
        partial: '部分输出',
        state: { ...baseSession, messages: [] },
        sessions: [],
        warnings: [],
        context: null,
        revision: useApp.getState().revision + 1,
      },
    });
    const state = useApp.getState();
    expect(state.live?.stopped).toBe(true);
    expect(state.queuedMessages).toEqual([{ id: 'm2', text: '第二条' }]);
  });

  it('clears queued messages on workspace/session switch', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    readyState(useApp);
    useApp.setState({ queuedMessages: [{ id: 'm2', text: '第二条' }], live: { turnId: 't1', running: true, items: [] } });
    useApp.getState().applyWorkspacePayload({
      workspace: 'F:\\ws',
      session: { ...baseSession, id: 's2' },
      sessions: [],
      warnings: [],
      memory: '',
      context: null,
      settings: makeBootstrap(0).settings,
      revision: 0,
    });
    expect(useApp.getState().queuedMessages).toEqual([]);
    expect(useApp.getState().live).toBeNull();
  });
});


describe('workspace tree, model profiles and delegation live state', () => {
  const baseSettings = () => ({
    ...makeBootstrap(0).settings,
    has_api_key: true,
    models: [
      { id: 'p1', model_name: 'deepseek-chat', api_key: 'sk-1', base_url: 'https://a.test', reasoning_effort: 'low' as const },
      { id: 'p2', model_name: 'gpt-4o-mini', api_key: 'sk-2', base_url: 'https://b.test', reasoning_effort: 'medium' as const },
    ],
    active_model_id: 'p1',
  });
  const baseSession = {
    id: 's1',
    title: '会话一',
    workspace: 'F:\\ws',
    created_at: '',
    updated_at: '',
    messages: [],
    summary: '',
    todos: [],
    context_snapshots: [],
  };

  it('routes delegation lifecycle and sub-agent events into live cards', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    useApp.setState({
      settings: baseSettings(),
      workspace: 'F:\\ws',
      session: baseSession,
      live: {
        turnId: 'turn-main',
        running: true,
        items: [
          { kind: 'user', id: 'u1', text: '调研' },
          { kind: 'assistant', id: 'a1', text: '', streaming: true },
        ],
      },
      delegations: {},
    });
    const source = FakeEventSource.instances[0];
    source.emit({
      type: 'ToolStarted',
      turn_id: 'turn-main',
      seq: 1,
      payload: { call_id: 'c-del', name: 'delegate_task', args: { role: 'researcher', goal: '调研' } },
    });
    let liveItems = useApp.getState().live?.items || [];
    expect(liveItems.some((item) => item.kind === 'delegation' && item.callId === 'c-del')).toBe(true);

    source.emit({
      type: 'DelegationCreated',
      turn_id: 'task-1',
      seq: 1,
      payload: {
        task_id: 'task-1',
        call_id: 'c-del',
        mode: 'sync',
        role: 'researcher',
        title: '调研',
        goal: '调研',
        tools: ['read_file'],
        status: 'queued',
        created_at: 't0',
      },
    });
    let delegation = useApp.getState().delegations['task-1'];
    expect(delegation?.callId).toBe('c-del');
    expect(delegation?.mode).toBe('sync');

    // 子 Agent 工具事件按 task_id 归属到委派卡片，不进入主轮次 live 门禁
    source.emit({
      type: 'ToolStarted',
      turn_id: 'task-1',
      seq: 2,
      payload: { task_id: 'task-1', call_id: 's1', name: 'read_file', args: { file_path: 'a.txt' } },
    });
    delegation = useApp.getState().delegations['task-1'];
    expect(delegation?.steps).toHaveLength(1);
    expect(delegation?.steps[0].name).toBe('read_file');
    expect(delegation?.steps[0].args_summary).toContain('file_path=a.txt');
    expect(delegation?.steps[0].status).toBe('running');

    source.emit({
      type: 'ToolFinished',
      turn_id: 'task-1',
      seq: 3,
      payload: {
        task_id: 'task-1',
        call_id: 's1',
        name: 'read_file',
        elapsed_ms: 15,
        ok: true,
        denied: false,
      },
    });
    delegation = useApp.getState().delegations['task-1'];
    expect(delegation?.steps[0].status).toBe('done');
    expect(delegation?.steps[0].elapsed_ms).toBe(15);

    source.emit({
      type: 'DelegationProgress',
      turn_id: 'task-1',
      seq: 4,
      payload: {
        task_id: 'task-1',
        role: 'researcher',
        title: '调研',
        status: 'running',
        elapsed_ms: 500,
        tokens_estimated: 120,
        tokens_input: 0,
        tokens_output: 0,
        tokens_final: false,
      },
    });
    delegation = useApp.getState().delegations['task-1'];
    expect(delegation?.elapsedMs).toBe(500);
    expect(delegation?.tokensEstimated).toBe(120);

    source.emit({
      type: 'DelegationFinished',
      turn_id: 'task-1',
      seq: 5,
      payload: {
        task_id: 'task-1',
        role: 'researcher',
        title: '调研',
        status: 'completed',
        result_summary: '调研结论',
        error: '',
        elapsed_ms: 900,
        tokens_estimated: 500,
        tokens_input: 300,
        tokens_output: 200,
        tokens_final: true,
      },
    });
    delegation = useApp.getState().delegations['task-1'];
    expect(delegation?.status).toBe('completed');
    expect(delegation?.tokensFinal).toBe(true);
    expect(delegation?.tokensInput).toBe(300);
    expect(delegation?.tokensOutput).toBe(200);
    expect(delegation?.resultSummary).toBe('调研结论');

    liveItems = useApp.getState().live?.items || [];
    expect(liveItems.filter((item) => item.kind === 'tool')).toHaveLength(0);
    const liveCard = liveItems.find((item) => item.kind === 'delegation');
    if (!liveCard || liveCard.kind !== 'delegation') throw new Error('missing live delegation card');
    expect(liveCard.taskId).toBe('task-1');
    expect(liveCard.status).toBe('completed');
    expect(liveCard.tokensFinal).toBe(true);
    expect(liveCard.steps[0].name).toBe('read_file');

    // 持久化记录随 model_changed 合并回委派状态
    source.emit({
      type: 'model_changed',
      revision: 2,
      changes: {
        session: {
          id: 's1',
          delegations: [
            {
              task_id: 'task-1',
              role: 'researcher',
              title: '调研',
              goal: '调研',
              tools: ['read_file'],
              status: 'completed',
              created_at: 't0',
              updated_at: 't1',
              call_id: 'c-del',
              mode: 'sync',
              elapsed_ms: 900,
              tokens_estimated: 500,
              tokens_input: 300,
              tokens_output: 200,
              tokens_final: true,
              steps: [
                {
                  call_id: 's1',
                  name: 'read_file',
                  args_summary: 'file_path=a.txt',
                  status: 'done',
                  elapsed_ms: 15,
                  ok: true,
                  denied: false,
                },
              ],
              result: { summary: '持久化结论' },
            },
          ],
        },
      },
    });
    expect(useApp.getState().delegations['task-1'].resultSummary).toBe('持久化结论');
  });

  it('runs workspace tree API actions and delete confirmation titles from the tree', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    useApp.setState({ settings: baseSettings(), workspace: 'F:\\ws', session: baseSession });
    const ws2Session = { ...baseSession, id: 's2', workspace: 'F:\\ws2', title: '二会话' };
    const openPayload: WorkspacePayload = {
      workspace: 'F:\\ws2',
      session: ws2Session,
      sessions: [{ id: 's2', title: '二会话', workspace: 'F:\\ws2', created_at: '', updated_at: '', message_count: 0 }],
      workspace_sessions: [
        { workspace: 'F:\\ws', name: 'ws', sessions: [] },
        { workspace: 'F:\\ws2', name: 'ws2', sessions: [{ id: 's2', title: '二会话', workspace: 'F:\\ws2', created_at: '', updated_at: '', message_count: 0 }] },
      ],
      warnings: [],
      memory: '',
      context: null,
      settings: baseSettings(),
      revision: 2,
    };
    const calls: Array<{ url: string; body: any }> = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const target = String(url);
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url: target, body });
      if (target.endsWith('/api/workspaces/open')) {
        return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(openPayload)) };
      }
      if (target.endsWith('/api/sessions') && init?.method === 'POST') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ...openPayload,
            workspace: 'F:\\ws3',
            session: { ...baseSession, id: 's3', workspace: 'F:\\ws3', title: '新会话' },
            sessions: [{ id: 's3', title: '新会话', workspace: 'F:\\ws3', created_at: '', updated_at: '', message_count: 0 }],
            workspace_sessions: [{ workspace: 'F:\\ws3', name: 'ws3', sessions: [{ id: 's3', title: '新会话', workspace: 'F:\\ws3', created_at: '', updated_at: '', message_count: 0 }] }],
            revision: 3,
          }),
        };
      }
      if (target.includes('/api/sessions/s-old')) {
        return { ok: true, status: 200, json: async () => ({ ...openPayload, revision: 4 }) };
      }
      throw new Error(`unexpected fetch: ${target}`);
    });

    await useApp.getState().openSessionInWorkspace('F:\\ws2', 's2');
    expect(calls[0].url).toBe('http://host/api/workspaces/open');
    expect(calls[0].body).toEqual({ path: 'F:\\ws2', session_id: 's2' });
    expect(useApp.getState().workspace).toBe('F:\\ws2');
    expect(useApp.getState().session?.id).toBe('s2');
    expect(useApp.getState().workspaceSessions).toHaveLength(2);

    await useApp.getState().newSessionInWorkspace('F:\\ws3');
    const createCall = calls[calls.length - 1];
    expect(createCall.url).toBe('http://host/api/sessions');
    expect(createCall.body).toEqual({ workspace: 'F:\\ws3' });
    expect(useApp.getState().workspace).toBe('F:\\ws3');

    useApp.setState({
      workspaceSessions: [
        {
          workspace: 'F:\\ws',
          name: 'ws',
          sessions: [{ id: 's-old', title: '旧会话标题', workspace: 'F:\\ws', created_at: '', updated_at: '', message_count: 0 }],
        },
      ],
    });
    useApp.getState().confirmDeleteSession('s-old', 'F:\\ws');
    expect(useApp.getState().confirmDialog?.message).toContain('旧会话标题');
    await useApp.getState().confirmAccept();
    const deleteCall = calls[calls.length - 1];
    expect(deleteCall.url).toBe('http://host/api/sessions/s-old?workspace=F%3A%5Cws');
  });

  it('persists model profile selection and per-profile reasoning level', async () => {
    const useApp = await loadStore();
    await useApp.getState().init();
    useApp.setState({ settings: baseSettings(), workspace: 'F:\\ws', session: baseSession });
    const calls: Array<{ url: string; body: any }> = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      calls.push({ url: String(url), body });
      let settings = baseSettings();
      if (body.active_model_id) {
        settings = {
          ...settings,
          active_model_id: body.active_model_id,
          models: body.models || settings.models,
        };
      } else if (body.models) {
        settings = { ...settings, models: body.models };
      }
      return { ok: true, status: 200, json: async () => ({ settings, revision: 9 }) };
    });

    await useApp.getState().selectModelProfile('p2');
    expect(calls[0].url).toBe('http://host/api/settings');
    expect(calls[0].body).toEqual({ active_model_id: 'p2' });
    expect(useApp.getState().settings?.active_model_id).toBe('p2');

    await useApp.getState().changeReasoningLevel('high');
    const body = calls[calls.length - 1].body;
    expect(body.active_model_id).toBe('p2');
    const p1 = body.models.find((p: any) => p.id === 'p1');
    const p2 = body.models.find((p: any) => p.id === 'p2');
    expect(p1.reasoning_effort).toBe('low');
    expect(p2.reasoning_effort).toBe('high');
    expect(useApp.getState().settings?.models?.find((p) => p.id === 'p2')?.reasoning_effort).toBe('high');
  });
});

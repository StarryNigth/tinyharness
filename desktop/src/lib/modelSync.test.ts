import { describe, expect, it } from 'vitest';
import { applyModelChanges, revisionDecision, type ModelState } from './modelSync';
import type { SessionState } from '../types';

function baseState(overrides: Partial<ModelState> = {}): ModelState {
  return {
    workspace: 'F:\\ws',
    session: null,
    sessions: [],
    workspaceSessions: [],
    warnings: [],
    memory: '',
    context: null,
    settings: null,
    modelStatus: null,
    ...overrides,
  };
}

function session(overrides: Partial<SessionState> = {}): SessionState {
  return {
    id: 's1',
    title: '会话一',
    workspace: 'F:\\ws',
    created_at: '',
    updated_at: '',
    messages: [],
    summary: '',
    todos: [],
    context_snapshots: [],
    ...overrides,
  };
}

describe('revisionDecision', () => {
  it('applies the next revision and ignores stale or duplicate frames', () => {
    expect(revisionDecision(0, 1)).toBe('apply');
    expect(revisionDecision(5, 6)).toBe('apply');
    expect(revisionDecision(5, 5)).toBe('ignore');
    expect(revisionDecision(5, 4)).toBe('ignore');
    expect(revisionDecision(5, 0)).toBe('ignore');
  });

  it('requests resync on a gap', () => {
    expect(revisionDecision(5, 7)).toBe('resync');
    expect(revisionDecision(0, 2)).toBe('resync');
  });
});

describe('applyModelChanges', () => {
  it('replaces whole slices and leaves untouched slices alone', () => {
    const state = baseState({
      settings: null,
      session: session(),
      memory: 'old',
      sessions: [{ id: 's1', title: '会话一', workspace: 'F:\\ws', created_at: '', updated_at: '', message_count: 0 }],
    });
    const next = applyModelChanges(state, {
      memory: 'new',
      workspace: 'F:\\other',
      warnings: ['w1'],
      context: null,
      status: { running: true, turn_id: 't1', session_id: 's1' },
    });
    expect(next.memory).toBe('new');
    expect(next.workspace).toBe('F:\\other');
    expect(next.warnings).toEqual(['w1']);
    expect(next.context).toBeNull();
    expect(next.modelStatus).toEqual({ running: true, turn_id: 't1', session_id: 's1' });
    // 未出现的切片保持原值（同一引用）
    expect(next.session).toBe(state.session);
    expect(next.sessions).toBe(state.sessions);
    expect(next.settings).toBe(state.settings);
  });

  it('shallow-merges a session patch with the same id', () => {
    const existing = session({
      messages: [{ id: 'm1', type: 'human', content: '你好' }],
      summary: 'old summary',
      todos: [{ name: 'a', description: '', status: '未完成' }],
    });
    const next = applyModelChanges(baseState({ session: existing }), {
      session: { id: 's1', summary: 'new summary', todos: [{ name: 'b', description: '', status: '已完成' }] },
    });
    expect(next.session?.id).toBe('s1');
    expect(next.session?.summary).toBe('new summary');
    expect(next.session?.todos[0].name).toBe('b');
    // 补丁没带的字段保留
    expect(next.session?.messages).toBe(existing.messages);
    expect(next.session?.title).toBe('会话一');
  });

  it('replaces the session when the patch switches to another id', () => {
    const existing = session({ messages: [{ id: 'm1', type: 'human', content: '旧会话' }], summary: '旧摘要' });
    const next = applyModelChanges(baseState({ session: existing }), {
      session: { id: 's2', title: '会话二', messages: [], summary: '', todos: [], context_snapshots: [] },
    });
    expect(next.session?.id).toBe('s2');
    expect(next.session?.title).toBe('会话二');
    expect(next.session?.messages).toEqual([]);
    expect(next.session?.summary).toBe('');
  });

  it('creates a session from a patch when none is open and supports null', () => {
    const created = applyModelChanges(baseState(), { session: { id: 's1', title: '新会话' } });
    expect(created.session?.id).toBe('s1');
    expect(created.session?.messages).toEqual([]);
    expect(created.session?.title).toBe('新会话');

    const cleared = applyModelChanges(created, { session: null });
    expect(cleared.session).toBeNull();
  });
});


describe('workspace session tree slice', () => {
  it('replaces workspaceSessions and keeps tree isolated per workspace', () => {
    const next = applyModelChanges(baseState(), {
      workspace_sessions: [
        {
          workspace: 'F:\\ws',
          name: 'ws',
          sessions: [
            { id: 's1', title: '会话一', workspace: 'F:\\ws', created_at: '', updated_at: '', message_count: 1 },
          ],
        },
        {
          workspace: 'F:\\ws2',
          name: 'ws2',
          sessions: [
            { id: 's2', title: '会话二', workspace: 'F:\\ws2', created_at: '', updated_at: '', message_count: 2 },
          ],
        },
      ],
    });
    expect(next.workspaceSessions).toHaveLength(2);
    expect(next.workspaceSessions[0].sessions[0].id).toBe('s1');
    expect(next.workspaceSessions[1].workspace).toBe('F:\\ws2');
    // 其它切片不变
    expect(next.workspace).toBe('F:\\ws');
  });
});

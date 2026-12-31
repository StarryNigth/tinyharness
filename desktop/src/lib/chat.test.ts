import { describe, expect, it } from 'vitest';
import { applyLiveEvent, buildChatItems, messageContentFromDict, noticeFromEvent } from './chat';
import type { EngineEvent, LiveItem, WireMessage } from '../types';

function event(type: string, seq: number, payload: any = {}): EngineEvent {
  return { type, turn_id: 't1', seq, payload };
}

describe('buildChatItems', () => {
  it('maps human/ai/tool messages into chat items and pairs tool results', () => {
    const messages: WireMessage[] = [
      { id: 'u1', type: 'human', content: '看看文件' },
      {
        id: 'a1',
        type: 'ai',
        content: '',
        tool_calls: [{ id: 'c1', name: 'read_file', args: { file_path: 'a.txt' } }],
      },
      { id: 't1', type: 'tool', content: 'hello', tool_call_id: 'c1', name: 'read_file', status: 'success' },
      { id: 'a2', type: 'ai', content: '文件内容是 hello' },
    ];
    const items = buildChatItems(messages);
    expect(items.map((i) => i.kind)).toEqual(['user', 'tool', 'assistant']);
    const tool = items[1];
    if (tool.kind !== 'tool') throw new Error('expected tool');
    expect(tool.done).toBe(true);
    expect(tool.ok).toBe(true);
    expect(tool.content).toBe('hello');
    expect(tool.denied).toBe(false);
  });

  it('marks denied tool results', () => {
    const messages: WireMessage[] = [
      { id: 'a1', type: 'ai', content: '', tool_calls: [{ id: 'c1', name: 'bash', args: {} }] },
      { id: 't1', type: 'tool', content: '用户拒绝了该工具调用（bash）。', tool_call_id: 'c1', status: 'success' },
    ];
    const tool = buildChatItems(messages).find((i) => i.kind === 'tool');
    if (!tool || tool.kind !== 'tool') throw new Error('missing tool');
    expect(tool.denied).toBe(true);
    expect(tool.ok).toBe(false);
  });
});

describe('applyLiveEvent', () => {
  it('streams tokens into one assistant item and finalizes on MessageComplete', () => {
    let items: LiveItem[] = [
      { kind: 'user', id: 'u', text: '嗨' },
      { kind: 'assistant', id: 'live-ai-1', text: '', streaming: true },
    ];
    items = applyLiveEvent(items, event('Token', 1, { text: '你' }));
    items = applyLiveEvent(items, event('Token', 2, { text: '好' }));
    const assistant = items[1];
    if (assistant.kind !== 'assistant') throw new Error('expected assistant');
    expect(assistant.text).toBe('你好');
    expect(assistant.streaming).toBe(true);

    items = applyLiveEvent(items, event('MessageComplete', 3, { message: { data: { content: '你好！' } } }));
    const finalAssistant = items[1];
    if (finalAssistant.kind !== 'assistant') throw new Error('expected assistant');
    expect(finalAssistant.text).toBe('你好！');
    expect(finalAssistant.streaming).toBe(false);
  });

  it('adds tool entries on ToolStarted and updates them on ToolFinished', () => {
    let items = applyLiveEvent([], event('ToolStarted', 1, { call_id: 'c1', name: 'read_file', args: { file_path: 'a' } }));
    expect(items).toHaveLength(1);
    items = applyLiveEvent(
      items,
      event('ToolFinished', 2, { call_id: 'c1', name: 'read_file', content: 'data', elapsed_ms: 12, ok: true, denied: false }),
    );
    const tool = items[0];
    if (tool.kind !== 'tool') throw new Error('expected tool');
    expect(tool.status).toBe('done');
    expect(tool.ok).toBe(true);
    expect(tool.content).toBe('data');
    expect(tool.elapsedMs).toBe(12);
  });
});

describe('noticeFromEvent', () => {
  it('formats compaction notices with snapshot path', () => {
    const notice = noticeFromEvent(
      event('CompactionNotice', 5, {
        summarized_count: 3,
        dropped_count: 0,
        summary_enabled: true,
        snapshot_path: 'context/llm_context/s.md',
        tokens_before: 800000,
      }),
    );
    expect(notice?.tone).toBe('info');
    expect(notice?.text).toContain('3 条旧消息已压缩进摘要');
    expect(notice?.text).toContain('context/llm_context/s.md');
  });

  it('formats summary failure and error events', () => {
    expect(noticeFromEvent(event('SummaryFailed', 1, { error: 'boom' }))?.tone).toBe('warn');
    expect(noticeFromEvent(event('ErrorEvent', 2, { message: 'net down' }))?.text).toBe('Error: net down');
  });

  it('formats offloaded tool output notices', () => {
    const notice = noticeFromEvent(
      event('ToolFinished', 3, { name: 'bash', offloaded_path: 'context/tools_context/x.txt', full_output_tokens: 30000 }),
    );
    expect(notice?.text).toContain('已落盘');
    expect(notice?.text).toContain('context/tools_context/x.txt');
  });
});

describe('messageContentFromDict', () => {
  it('extracts string and block-list content', () => {
    expect(messageContentFromDict({ data: { content: 'hi' } })).toBe('hi');
    expect(messageContentFromDict({ data: { content: [{ text: 'a' }, { text: 'b' }] } })).toBe('ab');
    expect(messageContentFromDict(null)).toBe('');
  });
});


describe('delegation chat items and live events', () => {
  it('renders historical delegation calls as cards instead of generic tool rows', () => {
    const messages: WireMessage[] = [
      { id: 'u1', type: 'human', content: '调研' },
      {
        id: 'a1',
        type: 'ai',
        content: '',
        tool_calls: [{ id: 'c1', name: 'delegate_task', args: { role: 'researcher', goal: '读文件' } }],
      },
      { id: 't1', type: 'tool', content: '子Agent任务 x 已结束：completed', tool_call_id: 'c1', status: 'success' },
      { id: 'a2', type: 'ai', content: '完成' },
    ];
    const records = [
      {
        task_id: 'task-1',
        role: 'researcher',
        title: '读文件',
        goal: '读文件',
        tools: ['read_file'],
        status: 'completed',
        created_at: '',
        updated_at: '',
        call_id: 'c1',
        mode: 'sync',
        elapsed_ms: 1500,
        tokens_estimated: 800,
        tokens_input: 300,
        tokens_output: 200,
        tokens_final: true,
        steps: [
          {
            call_id: 's1',
            name: 'read_file',
            args_summary: 'file_path=a.txt',
            status: 'done',
            elapsed_ms: 20,
            ok: true,
            denied: false,
          },
        ],
        result: { summary: '文件内容' },
        error: '',
      },
    ];
    const items = buildChatItems(messages, records);
    expect(items.map((i) => i.kind)).toEqual(['user', 'delegation', 'assistant']);
    const card = items[1];
    if (card.kind !== 'delegation') throw new Error('expected delegation');
    expect(card.taskId).toBe('task-1');
    expect(card.role).toBe('researcher');
    expect(card.mode).toBe('sync');
    expect(card.tokensFinal).toBe(true);
    expect(card.tokensInput + card.tokensOutput).toBe(500);
    expect(card.steps[0].name).toBe('read_file');
    expect(card.resultSummary).toBe('文件内容');
  });

  it('falls back to a generic tool entry when no delegation record matches call_id', () => {
    const messages: WireMessage[] = [
      {
        id: 'a1',
        type: 'ai',
        content: '',
        tool_calls: [{ id: 'c-old', name: 'start_delegation', args: {} }],
      },
      { id: 't1', type: 'tool', content: '已创建', tool_call_id: 'c-old', status: 'success' },
    ];
    const items = buildChatItems(messages, [
      { task_id: 'old', role: 'researcher', title: '', goal: '', tools: [], status: 'completed', created_at: '', updated_at: '' },
    ]);
    expect(items.map((i) => i.kind)).toEqual(['tool']);
  });

  it('creates a live delegation placeholder on ToolStarted and skips generic ToolFinished', () => {
    let items: LiveItem[] = [];
    items = applyLiveEvent(
      items,
      event('ToolStarted', 1, {
        call_id: 'c1',
        name: 'start_delegation',
        args: { role: 'researcher', goal: '调研' },
      }),
    );
    expect(items).toHaveLength(1);
    const card = items[0];
    if (card.kind !== 'delegation') throw new Error('expected delegation');
    expect(card.callId).toBe('c1');
    expect(card.mode).toBe('async');
    expect(card.role).toBe('researcher');
    expect(card.status).toBe('running');

    items = applyLiveEvent(items, event('ToolFinished', 2, { call_id: 'c1', name: 'start_delegation', content: 'task-1' }));
    expect(items).toHaveLength(1);
    expect(items[0].kind).toBe('delegation');
  });
});

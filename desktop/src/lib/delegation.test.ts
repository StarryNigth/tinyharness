import { describe, expect, it } from 'vitest';
import { sortTodos, todoMarker, todoSummary } from '../components/RightPanel';
import {
  delegationFlowText,
  delegationStatusLabel,
  delegationTokenText,
  stepMarker,
} from '../components/DelegationCard';
import type { Todo } from '../types';

describe('task plan helpers', () => {
  it('supports all four status markers and summary counts including failed', () => {
    expect(todoMarker('已完成')).toBe('✓');
    expect(todoMarker('正在进行')).toBe('~');
    expect(todoMarker('失败')).toBe('×');
    expect(todoMarker('未完成')).toBe('○');
    expect(todoMarker('unknown')).toBe('○');
    const todos: Todo[] = [
      { name: 'a', description: '', status: '已完成' },
      { name: 'b', description: '', status: '正在进行' },
      { name: 'c', description: '', status: '失败' },
      { name: 'd', description: '', status: '未完成' },
    ];
    const summary = todoSummary(todos);
    expect(summary).toContain('共 4 项');
    expect(summary).toContain('进行中 1');
    expect(summary).toContain('已完成 1');
    expect(summary).toContain('失败 1');
    expect(summary).toContain('未完成 1');
    expect(sortTodos(todos).map((t) => t.name)).toEqual(['b', 'd', 'c', 'a']);
  });
});

describe('delegation card helpers', () => {
  it('describes waiting/completed/failed main-flow states', () => {
    expect(delegationFlowText({ role: 'researcher', title: '调研', status: 'running', mode: 'sync' })).toContain(
      '主流程：已委派 researcher（调研），等待结果中…',
    );
    expect(delegationFlowText({ role: 'researcher', title: '调研', status: 'completed', mode: 'sync' })).toContain(
      '已收到 researcher（调研）的结果',
    );
    expect(delegationFlowText({ role: 'verifier', title: '测试', status: 'failed', mode: 'async' })).toContain(
      '委派失败',
    );
  });

  it('formats estimated vs calibrated tokens and step markers', () => {
    expect(delegationTokenText({ status: 'running', tokensEstimated: 120, tokensInput: 0, tokensOutput: 0, tokensFinal: false })).toBe(
      '≈ 120 tokens',
    );
    expect(
      delegationTokenText({ status: 'completed', tokensEstimated: 500, tokensInput: 300, tokensOutput: 200, tokensFinal: true }),
    ).toBe('500 tokens');
    expect(delegationStatusLabel('waiting_approval')).toBe('等待审批');
    expect(stepMarker('running', true, false)).toBe('…');
    expect(stepMarker('done', true, false)).toBe('✓');
    expect(stepMarker('done', false, false)).toBe('×');
    expect(stepMarker('done', false, true)).toBe('拒绝');
  });
});

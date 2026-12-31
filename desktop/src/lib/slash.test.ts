import { describe, expect, it } from 'vitest';
import { commandToken, isCompleteCommand, matchCommands, moveIndex } from './slash';
import type { CommandInfo } from '../types';

const COMMANDS: CommandInfo[] = [
  { name: '/help', description: '列出全部斜杠命令' },
  { name: '/clear', description: '清空当前会话' },
  { name: '/summary', description: '查看摘要' },
  { name: '/settings', description: '打开设置' },
];

describe('commandToken', () => {
  it('accepts a single slash word', () => {
    expect(commandToken('/')).toBe('/');
    expect(commandToken('/cl')).toBe('/cl');
    expect(commandToken('/clear')).toBe('/clear');
  });
  it('rejects normal text, leading spaces, arguments and multiline', () => {
    expect(commandToken('')).toBeNull();
    expect(commandToken('你好')).toBeNull();
    expect(commandToken(' /cl')).toBeNull();
    expect(commandToken('/clear now')).toBeNull();
    expect(commandToken('/clear\n')).toBeNull();
    expect(commandToken('看看 /etc/hosts')).toBeNull();
  });
});

describe('matchCommands', () => {
  it('filters by case-insensitive prefix', () => {
    expect(matchCommands('/', COMMANDS).map((c) => c.name)).toEqual(['/help', '/clear', '/summary', '/settings']);
    expect(matchCommands('/cl', COMMANDS).map((c) => c.name)).toEqual(['/clear']);
    expect(matchCommands('/s', COMMANDS).map((c) => c.name)).toEqual(['/summary', '/settings']);
    expect(matchCommands('/SET', COMMANDS).map((c) => c.name)).toEqual(['/settings']);
    expect(matchCommands('/zzz', COMMANDS)).toEqual([]);
    expect(matchCommands('/clear now', COMMANDS)).toEqual([]);
  });
});

describe('isCompleteCommand', () => {
  it('requires an exact trimmed case-insensitive match', () => {
    expect(isCompleteCommand('/clear', COMMANDS)?.name).toBe('/clear');
    expect(isCompleteCommand('  /CLEAR  ', COMMANDS)?.name).toBe('/clear');
    expect(isCompleteCommand('/cl', COMMANDS)).toBeNull();
    expect(isCompleteCommand('/clear now', COMMANDS)).toBeNull();
    expect(isCompleteCommand('你好', COMMANDS)).toBeNull();
  });
});

describe('moveIndex', () => {
  it('wraps around in both directions', () => {
    expect(moveIndex(0, 1, 4)).toBe(1);
    expect(moveIndex(3, 1, 4)).toBe(0);
    expect(moveIndex(0, -1, 4)).toBe(3);
    expect(moveIndex(0, 1, 0)).toBe(0);
  });
});

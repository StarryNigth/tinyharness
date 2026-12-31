import type { CommandInfo } from '../types';

export function commandToken(text: string): string | null {
  if (!text || !text.startsWith('/')) return null;
  if (/\s/.test(text)) return null;
  return text;
}

export function matchCommands(text: string, commands: CommandInfo[]): CommandInfo[] {
  const token = commandToken(text);
  if (token === null) return [];
  const prefix = token.toLowerCase();
  return commands.filter((command) => command.name.toLowerCase().startsWith(prefix));
}

export function isCompleteCommand(text: string, commands: CommandInfo[]): CommandInfo | null {
  const trimmed = (text || '').trim();
  const token = commandToken(trimmed);
  if (token === null) return null;
  const lowered = token.toLowerCase();
  return commands.find((command) => command.name.toLowerCase() === lowered) ?? null;
}

export function moveIndex(index: number, delta: number, count: number): number {
  if (count <= 0) return 0;
  return ((index + delta) % count + count) % count;
}

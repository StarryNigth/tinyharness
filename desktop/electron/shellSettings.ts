import fs from 'node:fs';
import path from 'node:path';

export interface WindowBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ShellSettings {
  windowBounds?: WindowBounds;
  backgroundCloseConfirmed: boolean;
}

export const DEFAULT_SHELL_SETTINGS: ShellSettings = {
  backgroundCloseConfirmed: false,
};

function validBounds(value: unknown): WindowBounds | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const v = value as Record<string, unknown>;
  const nums = ['x', 'y', 'width', 'height'].map((key) => v[key]);
  if (!nums.every((n) => typeof n === 'number' && Number.isFinite(n))) return undefined;
  const [x, y, width, height] = nums as number[];
  if (width < 600 || height < 400) return undefined;
  return { x, y, width, height };
}

export function parseShellSettings(raw: string): ShellSettings {
  try {
    const data = JSON.parse(raw);
    if (!data || typeof data !== 'object') return { ...DEFAULT_SHELL_SETTINGS };
    return {
      windowBounds: validBounds((data as Record<string, unknown>).windowBounds),
      backgroundCloseConfirmed: (data as Record<string, unknown>).backgroundCloseConfirmed === true,
    };
  } catch {
    return { ...DEFAULT_SHELL_SETTINGS };
  }
}

export function shellSettingsPath(userDataDir: string): string {
  return path.join(userDataDir, 'desktop', 'settings.json');
}

export function loadShellSettings(userDataDir: string): ShellSettings {
  try {
    return parseShellSettings(fs.readFileSync(shellSettingsPath(userDataDir), 'utf-8'));
  } catch {
    return { ...DEFAULT_SHELL_SETTINGS };
  }
}

export function saveShellSettings(userDataDir: string, settings: ShellSettings): void {
  try {
    const target = shellSettingsPath(userDataDir);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    const tmp = `${target}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(settings, null, 2), 'utf-8');
    fs.renameSync(tmp, target);
  } catch {
    // shell 设置写失败不影响运行
  }
}

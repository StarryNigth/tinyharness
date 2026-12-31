import { describe, expect, it } from 'vitest';
import { DEFAULT_SHELL_SETTINGS, parseShellSettings } from './shellSettings';

describe('parseShellSettings', () => {
  it('returns defaults for corrupt or invalid JSON', () => {
    expect(parseShellSettings('{broken')).toEqual(DEFAULT_SHELL_SETTINGS);
    expect(parseShellSettings('null')).toEqual(DEFAULT_SHELL_SETTINGS);
    expect(parseShellSettings('"text"')).toEqual(DEFAULT_SHELL_SETTINGS);
  });

  it('keeps valid bounds and confirmation flag', () => {
    const parsed = parseShellSettings(
      JSON.stringify({
        windowBounds: { x: 10, y: 20, width: 1280, height: 820 },
        backgroundCloseConfirmed: true,
      }),
    );
    expect(parsed.windowBounds).toEqual({ x: 10, y: 20, width: 1280, height: 820 });
    expect(parsed.backgroundCloseConfirmed).toBe(true);
  });

  it('drops invalid bounds but keeps the flag', () => {
    const parsed = parseShellSettings(
      JSON.stringify({ windowBounds: { x: 0, y: 0, width: 100, height: 100 }, backgroundCloseConfirmed: true }),
    );
    expect(parsed.windowBounds).toBeUndefined();
    expect(parsed.backgroundCloseConfirmed).toBe(true);
  });
});

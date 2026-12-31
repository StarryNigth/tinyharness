import type { ThemeOption } from '../types';

export function resolveTheme(option: ThemeOption, systemDark: boolean): 'light' | 'dark' {
  if (option === 'dark') return 'dark';
  if (option === 'light') return 'light';
  return systemDark ? 'dark' : 'light';
}

export function systemPrefersDark(): boolean {
  if (typeof window === 'undefined' || !window.matchMedia) return false;
  return window.matchMedia('(prefers-color-scheme: dark)').matches;
}

export function applyTheme(resolved: 'light' | 'dark'): void {
  if (typeof document === 'undefined') return;
  document.documentElement.classList.toggle('dark', resolved === 'dark');
  document.documentElement.dataset.theme = resolved;
  try {
    window.tinycoder?.setTitleBarTheme?.(resolved);
  } catch {
    // 非 Electron 环境下忽略
  }
}

export function watchSystemTheme(onChange: (dark: boolean) => void): () => void {
  if (typeof window === 'undefined' || !window.matchMedia) return () => {};
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  const listener = (event: MediaQueryListEvent) => onChange(event.matches);
  media.addEventListener('change', listener);
  return () => media.removeEventListener('change', listener);
}

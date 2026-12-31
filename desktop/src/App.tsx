import { useEffect } from 'react';
import { useApp } from './store';
import { applyTheme, resolveTheme, systemPrefersDark, watchSystemTheme } from './lib/theme';
import Welcome from './components/Welcome';
import Workspace from './components/Workspace';
import SettingsDialog from './components/dialogs/SettingsDialog';
import ApprovalDialog from './components/dialogs/ApprovalDialog';
import ConfirmDialog from './components/dialogs/ConfirmDialog';
import AboutDialog from './components/dialogs/AboutDialog';

export default function App() {
  const ready = useApp((s) => s.ready);
  const initError = useApp((s) => s.initError);
  const windowType = useApp((s) => s.windowType);
  const themeOption = useApp((s) => (s.windowType === 'welcome' ? 'system' : s.settings?.theme || 'system'));

  useEffect(() => {
    void useApp.getState().init();
    const off = window.tinycoder?.onCommand?.((command) => {
      if (command === 'about') useApp.getState().setAboutOpen(true);
      else if (command === 'settings') useApp.getState().openSettings('settings');
    });
    return () => {
      off?.();
    };
  }, []);

  useEffect(() => {
    const apply = () => applyTheme(resolveTheme(themeOption, systemPrefersDark()));
    apply();
    return watchSystemTheme(() => {
      if (themeOption === 'system') apply();
    });
  }, [themeOption]);

  if (!ready) {
    return (
      <div className="flex h-full items-center justify-center" style={{ color: 'var(--muted)' }}>
        正在加载…
      </div>
    );
  }

  if (initError) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">
        <div className="text-base font-semibold">桌面端启动失败</div>
        <div style={{ color: 'var(--muted)' }}>{initError}</div>
      </div>
    );
  }

  if (windowType === 'welcome') {
    return <Welcome />;
  }

  return (
    <>
      <Workspace />
      <SettingsDialog />
      <ApprovalDialog />
      <ConfirmDialog />
      <AboutDialog />
    </>
  );
}

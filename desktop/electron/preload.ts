import { contextBridge, ipcRenderer } from 'electron';

const api = {
  getWindowInfo: () => ipcRenderer.invoke('tinycoder:window-info'),
  pickFolder: () => ipcRenderer.invoke('tinycoder:pick-folder'),
  openMain: () => ipcRenderer.invoke('tinycoder:open-main'),
  setTitleBarTheme: (theme: 'light' | 'dark') => ipcRenderer.send('tinycoder:titlebar-theme', theme),
  onCommand: (callback: (command: string) => void) => {
    const listener = (_event: unknown, command: string) => callback(command);
    ipcRenderer.on('tinycoder:command', listener);
    return () => ipcRenderer.removeListener('tinycoder:command', listener);
  },
};

contextBridge.exposeInMainWorld('tinycoder', api);

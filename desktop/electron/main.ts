import {
  app,
  BrowserWindow,
  Menu,
  Tray,
  dialog,
  ipcMain,
  protocol,
  session,
  shell,
  type MenuItemConstructorOptions,
} from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { startHost, type HostHandle } from './host';
import { loadShellSettings, saveShellSettings, type ShellSettings } from './shellSettings';

app.setName('TinyCoder');
if (process.env.TINYCODER_USER_DATA_DIR) {
  app.setPath('userData', path.resolve(process.env.TINYCODER_USER_DATA_DIR));
}

const DEV_URL = process.env.TINYCODER_DEV_URL || '';
const isDev = Boolean(DEV_URL);
const DEV_ORIGIN = isDev ? new URL(DEV_URL).origin : '';
const APP_ORIGIN = 'app://bundle';

let host: HostHandle | null = null;
let mainWindow: BrowserWindow | null = null;
let welcomeWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let shellSettings: ShellSettings = loadShellSettings(app.getPath('userData'));
let isQuitting = false;
let quittingConfirmed = false;
let crashDialogOpen = false;
let boundsTimer: NodeJS.Timeout | null = null;

protocol.registerSchemesAsPrivileged([
  {
    scheme: 'app',
    privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true },
  },
]);

function resourcePath(...parts: string[]): string {
  return path.join(__dirname, '..', 'resources', ...parts);
}

function projectRoot(): string {
  return process.env.TINYCODER_PROJECT_ROOT || path.resolve(__dirname, '..', '..');
}

function hostLogPath(): string {
  return path.join(app.getPath('userData'), 'logs', 'host.log');
}

function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('timeout')), ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (err) => {
        clearTimeout(timer);
        reject(err);
      },
    );
  });
}

async function hostFetch<T = any>(pathname: string, init: RequestInit = {}, timeoutMs = 5000): Promise<T> {
  if (!host) throw new Error('Host 尚未就绪');
  const headers: Record<string, string> = {
    'X-TinyCoder-Desktop-Token': host.token,
    'Content-Type': 'application/json',
    ...(init.headers as Record<string, string> | undefined),
  };
  const response = await withTimeout(fetch(`${host.url}${pathname}`, { ...init, headers }), timeoutMs);
  if (!response.ok) {
    let detail = `${response.status}`;
    try {
      const body = await response.json();
      if (body && body.detail) detail = String(body.detail);
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

// ------------------------------------------------------------ 自定义协议

const MIME: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.json': 'application/json',
  '.map': 'application/json',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
};

function registerAppProtocol(): void {
  if (isDev) return;
  const rendererRoot = path.join(__dirname, '..', 'dist', 'renderer');
  protocol.handle('app', async (request) => {
    try {
      const url = new URL(request.url);
      if (url.host !== 'bundle') return new Response('not found', { status: 404 });
      let relative = decodeURIComponent(url.pathname);
      if (relative === '/' || relative === '') relative = '/index.html';
      const filePath = path.normalize(path.join(rendererRoot, relative));
      if (!filePath.startsWith(rendererRoot)) return new Response('forbidden', { status: 403 });
      const data = await fs.promises.readFile(filePath);
      const ext = path.extname(filePath).toLowerCase();
      return new Response(new Uint8Array(data), {
        headers: { 'content-type': MIME[ext] || 'application/octet-stream' },
      });
    } catch {
      return new Response('not found', { status: 404 });
    }
  });
}

// ------------------------------------------------------------ 安全 / 窗口

function attachSecurity(win: BrowserWindow): void {
  const allowedOrigins = isDev ? [DEV_ORIGIN] : [APP_ORIGIN];
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://') || url.startsWith('http://')) {
      void shell.openExternal(url);
    }
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (!allowedOrigins.some((origin) => url.startsWith(origin))) {
      event.preventDefault();
      if (url.startsWith('https://')) void shell.openExternal(url);
    }
  });
  win.webContents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown') return;
    const key = input.key.toLowerCase();
    const devtools = key === 'f12' || (input.control && input.shift && key === 'i');
    if (devtools) {
      event.preventDefault();
      win.webContents.toggleDevTools();
    }
  });
}

function loadRenderer(win: BrowserWindow, windowType: 'welcome' | 'main'): void {
  if (isDev) {
    void win.loadURL(`${DEV_URL}/?window=${windowType}`);
  } else {
    void win.loadURL(`${APP_ORIGIN}/index.html?window=${windowType}`);
  }
}

function windowTitleBarOverlay(): Record<string, unknown> {
  return {
    titleBarStyle: 'hidden' as const,
    titleBarOverlay: { color: '#f7f8fa', symbolColor: '#111827', height: 40 },
  };
}

function applyTitleBarTheme(theme: string): void {
  if (process.platform !== 'win32' || !mainWindow || mainWindow.isDestroyed()) return;
  try {
    mainWindow.setTitleBarOverlay({
      color: theme === 'dark' ? '#1b1c20' : '#f7f8fa',
      symbolColor: theme === 'dark' ? '#e8eaed' : '#111827',
      height: 40,
    });
  } catch {
    // 平台不支持时忽略
  }
}

function scheduleBoundsSave(win: BrowserWindow): void {
  if (boundsTimer) clearTimeout(boundsTimer);
  boundsTimer = setTimeout(() => {
    if (!win || win.isDestroyed() || win.isMinimized() || win.isMaximized()) return;
    const bounds = win.getNormalBounds();
    shellSettings = { ...shellSettings, windowBounds: bounds };
    saveShellSettings(app.getPath('userData'), shellSettings);
  }, 400);
}

function createMainWindow(): BrowserWindow {
  const bounds = shellSettings.windowBounds;
  const win = new BrowserWindow({
    x: bounds?.x,
    y: bounds?.y,
    width: bounds?.width ?? 1280,
    height: bounds?.height ?? 820,
    minWidth: 1000,
    minHeight: 700,
    title: 'TinyCoder',
    icon: resourcePath('icon.ico'),
    show: false,
    backgroundColor: '#15161a',
    ...windowTitleBarOverlay(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  attachSecurity(win);
  win.once('ready-to-show', () => win.show());
  win.on('close', (event) => {
    if (isQuitting) return;
    event.preventDefault();
    if (shellSettings.backgroundCloseConfirmed) {
      win.hide();
      return;
    }
    void (async () => {
      const result = await dialog.showMessageBox(win, {
        type: 'info',
        title: 'TinyCoder',
        message: '正在运行的任务不会中断，可在系统托盘中重新打开窗口',
        buttons: ['确认', '取消'],
        defaultId: 0,
        cancelId: 1,
        noLink: true,
      });
      if (result.response === 0) {
        shellSettings = { ...shellSettings, backgroundCloseConfirmed: true };
        saveShellSettings(app.getPath('userData'), shellSettings);
        win.hide();
      }
    })();
  });
  win.on('move', () => scheduleBoundsSave(win));
  win.on('resize', () => scheduleBoundsSave(win));
  win.on('closed', () => {
    if (mainWindow === win) mainWindow = null;
  });
  loadRenderer(win, 'main');
  return win;
}

function createWelcomeWindow(): BrowserWindow {
  const win = new BrowserWindow({
    width: 600,
    height: 700,
    resizable: false,
    maximizable: false,
    title: 'TinyCoder',
    icon: resourcePath('icon.ico'),
    show: false,
    backgroundColor: '#15161a',
    ...windowTitleBarOverlay(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  attachSecurity(win);
  win.once('ready-to-show', () => win.show());
  win.on('closed', () => {
    if (welcomeWindow === win) welcomeWindow = null;
  });
  loadRenderer(win, 'welcome');
  return win;
}

function showMainWindow(): void {
  if (!mainWindow || mainWindow.isDestroyed()) {
    mainWindow = createMainWindow();
  }
  if (welcomeWindow && !welcomeWindow.isDestroyed()) {
    const w = welcomeWindow;
    welcomeWindow = null;
    w.close();
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function showWelcomeWindow(): void {
  if (!welcomeWindow || welcomeWindow.isDestroyed()) {
    welcomeWindow = createWelcomeWindow();
  }
  welcomeWindow.show();
  welcomeWindow.focus();
}

function focusExistingWindow(): void {
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  } else if (welcomeWindow && !welcomeWindow.isDestroyed()) {
    welcomeWindow.show();
    welcomeWindow.focus();
  } else if (host) {
    showMainWindow();
  }
}

// ------------------------------------------------------------ 托盘 / 菜单 / 退出

function setupTray(): void {
  try {
    tray = new Tray(resourcePath('tray.ico'));
    tray.setToolTip('TinyCoder');
    tray.on('click', () => showMainWindow());
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: '打开 TinyCoder', click: () => showMainWindow() },
        { type: 'separator' },
        { label: '退出 TinyCoder', click: () => requestQuit() },
      ]),
    );
  } catch {
    tray = null;
  }
}

function setupMenu(): void {
  const template: MenuItemConstructorOptions[] = [
    {
      label: 'TinyCoder',
      submenu: [
        {
          label: '关于 TinyCoder',
          click: () => mainWindow?.webContents.send('tinycoder:command', 'about'),
        },
        {
          label: '设置…',
          accelerator: 'CmdOrCtrl+,',
          click: () => mainWindow?.webContents.send('tinycoder:command', 'settings'),
        },
        { type: 'separator' },
        {
          label: '开发者工具',
          accelerator: 'F12',
          click: () => {
            const win = BrowserWindow.getFocusedWindow() ?? mainWindow ?? welcomeWindow;
            win?.webContents.toggleDevTools();
          },
        },
        { label: '重新加载', role: 'reload' },
        { type: 'separator' },
        { label: '退出', click: () => requestQuit() },
      ],
    },
    {
      label: '编辑',
      submenu: [
        { role: 'undo', label: '撤销' },
        { role: 'redo', label: '重做' },
        { type: 'separator' },
        { role: 'cut', label: '剪切' },
        { role: 'copy', label: '复制' },
        { role: 'paste', label: '粘贴' },
        { role: 'selectAll', label: '全选' },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function requestQuit(): void {
  app.quit();
}

async function attemptQuit(): Promise<void> {
  if (isQuitting) return;
  let running = false;
  let turnId = '';
  if (host) {
    try {
      const status = await hostFetch<{ running: boolean; turn_id: string }>('/api/status', {}, 2000);
      running = Boolean(status.running);
      turnId = status.turn_id || '';
    } catch {
      running = true; // 超时 / 查询失败按运行中处理
    }
  }
  if (running && !quittingConfirmed) {
    const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : undefined;
    const result = await dialog.showMessageBox(win as BrowserWindow, {
      type: 'warning',
      title: '退出 TinyCoder？',
      message: '退出 TinyCoder？',
      detail: '正在运行的任务将会中断',
      buttons: ['退出', '取消'],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
    });
    if (result.response !== 0) return;
  }
  quittingConfirmed = true;
  isQuitting = true;
  if (running && turnId && host) {
    try {
      await hostFetch(`/api/turns/${turnId}/cancel`, { method: 'POST' }, 500);
    } catch {
      // ignore
    }
  }
  if (host) {
    host.markStopping();
    await host.stop();
  }
  app.quit();
}

// ------------------------------------------------------------ Host 生命周期

function onHostCrash(code: number | null): void {
  if (isQuitting || crashDialogOpen) return;
  crashDialogOpen = true;
  void (async () => {
    const result = await dialog.showMessageBox({
      type: 'error',
      title: 'TinyCoder Host 异常退出',
      message: `本地 Host 意外退出（退出码 ${code ?? '未知'}）`,
      detail: `日志文件：${hostLogPath()}`,
      buttons: ['重启 Host', '查看日志', '退出'],
      defaultId: 0,
      cancelId: 2,
      noLink: true,
    });
    crashDialogOpen = false;
    if (result.response === 0) {
      await restartHost();
    } else if (result.response === 1) {
      void shell.openPath(hostLogPath());
      onHostCrash(code);
    } else {
      requestQuit();
    }
  })();
}

async function launchHost(): Promise<HostHandle> {
  const handle = await startHost({
    isPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    projectRoot: projectRoot(),
    userDataDir: app.getPath('userData'),
    python: process.env.TINYCODER_PYTHON,
  });
  handle.onCrash(onHostCrash);
  return handle;
}

async function restartHost(): Promise<void> {
  if (host) {
    host.markStopping();
    await host.stop();
  }
  try {
    host = await launchHost();
  } catch (err) {
    await dialog.showMessageBox({
      type: 'error',
      title: 'TinyCoder',
      message: '重启 Host 失败',
      detail: String(err instanceof Error ? err.message : err),
      buttons: ['退出'],
      noLink: true,
    });
    requestQuit();
    return;
  }
  for (const win of [mainWindow, welcomeWindow]) {
    if (win && !win.isDestroyed()) win.webContents.reload();
  }
}

// ------------------------------------------------------------ IPC

function registerIpc(): void {
  ipcMain.handle('tinycoder:window-info', (event) => {
    const windowType =
      welcomeWindow && !welcomeWindow.isDestroyed() && event.sender === welcomeWindow.webContents
        ? 'welcome'
        : 'main';
    return {
      hostUrl: host?.url || '',
      appVersion: app.getVersion(),
      platform: process.platform,
      windowType,
    };
  });
  ipcMain.handle('tinycoder:pick-folder', async (event) => {
    const win = BrowserWindow.fromWebContents(event.sender) ?? undefined;
    const result = await dialog.showOpenDialog(win as BrowserWindow, {
      title: '选择工作区',
      properties: ['openDirectory'],
    });
    if (result.canceled || !result.filePaths.length) return null;
    return result.filePaths[0];
  });
  ipcMain.handle('tinycoder:open-main', () => {
    showMainWindow();
  });
  ipcMain.on('tinycoder:titlebar-theme', (_event, theme) => {
    applyTitleBarTheme(String(theme));
  });
}

// ------------------------------------------------------------ 启动

async function bootstrap(): Promise<void> {
  shellSettings = loadShellSettings(app.getPath('userData'));
  registerAppProtocol();
  session.defaultSession.webRequest.onBeforeSendHeaders((details, callback) => {
    if (host && details.url.startsWith(host.url)) {
      details.requestHeaders['X-TinyCoder-Desktop-Token'] = host.token;
    }
    callback({ requestHeaders: details.requestHeaders });
  });
  registerIpc();
  setupMenu();

  try {
    host = await launchHost();
  } catch (err) {
    dialog.showErrorBox('TinyCoder 无法启动', String(err instanceof Error ? err.message : err));
    app.quit();
    return;
  }

  setupTray();

  let hasKey = false;
  try {
    const status = await hostFetch<{ has_api_key: boolean }>('/api/status');
    hasKey = Boolean(status.has_api_key);
  } catch {
    hasKey = true; // 查询失败时进入主窗口，由界面展示错误
  }
  if (hasKey) {
    showMainWindow();
  } else {
    showWelcomeWindow();
  }
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => focusExistingWindow());

  app.whenReady().then(bootstrap);

  app.on('before-quit', (event) => {
    if (isQuitting) return;
    event.preventDefault();
    void attemptQuit();
  });

  app.on('window-all-closed', () => {
    // 主窗口关闭到托盘时窗口对象仍存在（只是 hide），不会触发此事件
    app.quit();
  });

  app.on('will-quit', () => {
    try {
      tray?.destroy();
    } catch {
      // ignore
    }
  });
}

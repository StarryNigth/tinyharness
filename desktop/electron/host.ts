import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export interface HostHandle {
  url: string;
  token: string;
  child: ChildProcess;
  logPath: string;
  stop(): Promise<void>;
  onCrash(callback: (code: number | null) => void): void;
  markStopping(): void;
}

export interface StartHostOptions {
  isPackaged: boolean;
  resourcesPath: string;
  projectRoot: string;
  userDataDir: string;
  python?: string;
}

function logLine(logPath: string, line: string): void {
  try {
    fs.appendFileSync(logPath, line.endsWith('\n') ? line : `${line}\n`, 'utf-8');
  } catch {
    // ignore log failures
  }
}

export function hostLaunchCommand(options: StartHostOptions): { command: string; args: string[]; cwd: string } {
  if (options.isPackaged) {
    const exe =
      process.platform === 'win32'
        ? path.join(options.resourcesPath, 'host', 'tinycoder-host', 'tinycoder-host.exe')
        : path.join(options.resourcesPath, 'host', 'tinycoder-host', 'tinycoder-host');
    return { command: exe, args: [], cwd: options.resourcesPath };
  }
  const python = options.python || process.env.TINYCODER_PYTHON || 'python';
  return { command: python, args: ['-m', 'host'], cwd: options.projectRoot };
}

export async function startHost(options: StartHostOptions): Promise<HostHandle> {
  const token = crypto.randomBytes(24).toString('hex');
  const logsDir = path.join(options.userDataDir, 'logs');
  fs.mkdirSync(logsDir, { recursive: true });
  const logPath = path.join(logsDir, 'host.log');
  const { command, args, cwd } = hostLaunchCommand(options);
  logLine(logPath, `[${new Date().toISOString()}] starting host: ${command} ${args.join(' ')} (cwd=${cwd})`);

  const child = spawn(command, args, {
    cwd,
    env: {
      ...process.env,
      TINYCODER_HOST_TOKEN: token,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
    },
    stdio: ['pipe', 'pipe', 'pipe'],
    windowsHide: true,
  });

  const crashCallbacks: Array<(code: number | null) => void> = [];
  let stopping = false;
  const exitPromise = new Promise<void>((resolve) => {
    child.once('exit', () => resolve());
  });

  child.stderr?.setEncoding('utf-8');
  child.stderr?.on('data', (chunk: string) => {
    for (const line of String(chunk).split(/\r?\n/)) {
      if (line.trim()) logLine(logPath, `[stderr] ${line}`);
    }
  });

  const url = await new Promise<string>((resolve, reject) => {
    let buffer = '';
    const timer = setTimeout(() => {
      reject(new Error(`Host 启动超时（30 秒内未输出 ready）\n${command} ${args.join(' ')}`));
    }, 30000);

    const onData = (chunk: string) => {
      buffer += chunk;
      let idx: number;
      while ((idx = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 1);
        if (!line) continue;
        try {
          const message = JSON.parse(line);
          if (message && message.event === 'ready' && typeof message.port === 'number') {
            clearTimeout(timer);
            child.stdout?.off('data', onData);
            resolve(`http://127.0.0.1:${message.port}`);
            return;
          }
        } catch {
          // 非 JSON 的普通输出
        }
        logLine(logPath, `[stdout] ${line}`);
      }
    };
    child.stdout?.setEncoding('utf-8');
    child.stdout?.on('data', onData);
    child.once('error', (err) => {
      clearTimeout(timer);
      reject(new Error(`无法启动 Host（${command}）：${err.message}`));
    });
    child.once('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`Host 在就绪前退出（退出码 ${code}），详见 ${logPath}`));
    });
  });

  let crashNotified = false;
  child.on('exit', (code, signal) => {
    logLine(logPath, `[${new Date().toISOString()}] host exited code=${code} signal=${signal}`);
    if (!stopping && !crashNotified) {
      crashNotified = true;
      for (const cb of crashCallbacks) {
        try {
          cb(code);
        } catch {
          // ignore
        }
      }
    }
  });

  const handle: HostHandle = {
    url,
    token,
    child,
    logPath,
    markStopping() {
      stopping = true;
    },
    onCrash(callback) {
      crashCallbacks.push(callback);
    },
    async stop() {
      stopping = true;
      if (child.exitCode !== null) return;
      try {
        child.stdin?.end();
      } catch {
        // ignore
      }
      try {
        child.kill();
      } catch {
        // ignore
      }
      const exited = await Promise.race([
        exitPromise.then(() => true),
        new Promise<boolean>((resolve) => setTimeout(() => resolve(false), 2500)),
      ]);
      if (!exited && process.platform === 'win32' && child.pid) {
        try {
          spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true });
        } catch {
          // ignore
        }
      }
    },
  };
  return handle;
}

// 验证打包后的 win-unpacked 应用：app:// 协议、内置 Host、Welcome 页面。
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const exe = path.join(root, 'release', 'win-unpacked', 'TinyCoder.exe');
const smokeRoot = path.join(root, '.smoke-packaged');
fs.rmSync(smokeRoot, { recursive: true, force: true });
const homeDir = path.join(smokeRoot, 'home');
const userDataDir = path.join(smokeRoot, 'userdata');
fs.mkdirSync(homeDir, { recursive: true });

const DEBUG_PORT = 9334;
const env = {
  ...process.env,
  USERPROFILE: homeDir,
  HOME: homeDir,
  TINYCODER_USER_DATA_DIR: userDataDir,
};
for (const key of ['DEEPSEEK_API_KEY', 'DEEPSEEK_API_URL', 'TAVILY_API_KEY', 'TINYCODER_DEV_URL']) delete env[key];

const child = spawn(exe, [`--remote-debugging-port=${DEBUG_PORT}`], { env, stdio: ['ignore', 'pipe', 'pipe'] });
let logs = '';
child.stdout.on('data', (d) => (logs += d));
child.stderr.on('data', (d) => (logs += d));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function listTargets() {
  for (let i = 0; i < 100; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`);
      const pages = (await res.json()).filter((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      if (pages.length) return pages;
    } catch {
      // retry
    }
    await sleep(250);
  }
  throw new Error('CDP not ready');
}

async function evaluate(wsUrl, expression) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });
  const value = await new Promise((resolve) => {
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id === 1) resolve(msg.result?.result?.value);
    };
    ws.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate', params: { expression, awaitPromise: true, returnByValue: true } }));
  });
  ws.close();
  return value;
}

let failed = false;
try {
  const pages = await listTargets();
  const welcome = pages.find((p) => p.url.startsWith('app://bundle/'));
  if (!welcome) throw new Error(`app:// page not found: ${pages.map((p) => p.url)}`);
  let text = '';
  for (let i = 0; i < 40; i++) {
    text = await evaluate(welcome.webSocketDebuggerUrl, 'document.body.innerText');
    if (text) break;
    await sleep(250);
  }
  console.log('PACKAGED URL:', welcome.url);
  console.log('PACKAGED TEXT:', JSON.stringify(text.slice(0, 100)));
  if (!text.includes('TinyCoder') || !text.includes('保存并继续')) throw new Error('packaged welcome text missing');
  const info = await evaluate(welcome.webSocketDebuggerUrl, 'window.tinycoder.getWindowInfo()');
  console.log('WINDOW INFO:', JSON.stringify(info));
  if (!info?.hostUrl || info.windowType !== 'welcome') throw new Error('window info invalid');
  const logFile = path.join(userDataDir, 'logs', 'host.log');
  console.log('HOST LOG HEAD:', fs.readFileSync(logFile, 'utf-8').slice(0, 180));
  console.log('PACKAGED SMOKE OK');
} catch (err) {
  failed = true;
  console.error('PACKAGED SMOKE FAILED:', err);
  console.error('LOGS:', logs.slice(-1500));
} finally {
  try {
    spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true });
  } catch {
    // ignore
  }
  process.exit(failed ? 1 : 0);
}

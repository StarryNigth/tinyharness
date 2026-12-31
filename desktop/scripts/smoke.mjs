// 开发冒烟脚本：启动 Vite + Electron（带远程调试端口），通过 CDP 检查 Welcome 与主窗口渲染。
// 用法：node scripts/smoke.mjs
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import electronPath from 'electron';
import { buildElectron } from './build-electron.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(root, '..');
const smokeRoot = path.join(root, '.smoke');
fs.rmSync(smokeRoot, { recursive: true, force: true });
const homeDir = path.join(smokeRoot, 'home');
const userDataDir = path.join(smokeRoot, 'userdata');
const workspaceDir = path.join(smokeRoot, 'workspace');
fs.mkdirSync(homeDir, { recursive: true });
fs.mkdirSync(workspaceDir, { recursive: true });

function startMockModel() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      let body = '';
      req.on('data', (chunk) => (body += chunk));
      req.on('end', () => {
        let payload = {};
        try {
          payload = JSON.parse(body || '{}');
        } catch {
          // ignore
        }
        const messages = Array.isArray(payload.messages) ? payload.messages : [];
        const last = messages[messages.length - 1] || {};
        const lastContent = typeof last.content === 'string' ? last.content : JSON.stringify(last.content || '');
        const textOf = (m) => (typeof m.content === 'string' ? m.content : JSON.stringify(m.content || ''));
        const systemText = messages
          .filter((m) => m.role === 'system' || m.role === 'developer')
          .map(textOf)
          .join('\n');
        const userTexts = messages.filter((m) => m.role === 'user').map(textOf);
        const latestUser = userTexts[userTexts.length - 1] || lastContent;
        const toolNames = (Array.isArray(payload.tools) ? payload.tools : []).map(
          (t) => (t && t.function && t.function.name) || (t && t.name) || '',
        );
        const isMain = toolNames.includes('delegate_task') || toolNames.includes('start_delegation');
        const send = (delta, finish = 'stop') => {
          res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
          const chunk = (d, finishReason = null) =>
            `data: ${JSON.stringify({
              id: 'chatcmpl-smoke',
              object: 'chat.completion.chunk',
              created: Math.floor(Date.now() / 1000),
              model: 'mock',
              choices: [{ index: 0, delta: d, finish_reason: finishReason }],
            })}\n\n`;
          res.write(chunk(delta));
          res.write(chunk({}, finish));
          res.write('data: [DONE]\n\n');
          res.end();
        };
        if (systemText.includes('<task-notification>')) {
          send({ role: 'assistant', content: '后台任务已汇总' });
          return;
        }
        if (last.role === 'tool' && latestUser.includes('做个计划')) {
          send({ role: 'assistant', content: '计划已更新' });
          return;
        }
        if (isMain && latestUser.includes('做个计划')) {
          send(
            {
              role: 'assistant',
              content: '',
              tool_calls: [
                {
                  index: 0,
                  id: 'call_smoke_todo_1',
                  type: 'function',
                  function: {
                    name: 'write_todos',
                    arguments: JSON.stringify({
                      todos: [
                        { name: '完成步骤', description: '', status: 'completed' },
                        { name: '进行步骤', description: '', status: 'in_progress' },
                        { name: '失败步骤', description: '', status: 'failed' },
                        { name: '待办步骤', description: '', status: 'pending' },
                      ],
                    }),
                  },
                },
              ],
            },
            'tool_calls',
          );
          return;
        }
        if (last.role === 'tool') {
          if (isMain) {
            send({ role: 'assistant', content: latestUser.includes('异步任务') ? '已派发异步任务' : '已派发子任务' });
          } else {
            send({ role: 'assistant', content: '已完成写入' });
          }
          return;
        }
        if (isMain && latestUser.includes('写文件')) {
          send(
            {
              role: 'assistant',
              content: '',
              tool_calls: [
                {
                  index: 0,
                  id: 'call_smoke_delegate_1',
                  type: 'function',
                  function: {
                    name: 'delegate_task',
                    arguments: JSON.stringify({ role: 'implementer', goal: '写文件：把 来自mock 写入 smoke.txt', title: '写文件' }),
                  },
                },
              ],
            },
            'tool_calls',
          );
          return;
        }
        if (!isMain && latestUser.includes('写文件')) {
          send(
            {
              role: 'assistant',
              content: '',
              tool_calls: [
                {
                  index: 0,
                  id: 'call_smoke_1',
                  type: 'function',
                  function: { name: 'write_file', arguments: JSON.stringify({ file_path: 'smoke.txt', content: '来自mock' }) },
                },
              ],
            },
            'tool_calls',
          );
          return;
        }
        if (isMain && latestUser.includes('异步任务')) {
          send(
            {
              role: 'assistant',
              content: '',
              tool_calls: [
                {
                  index: 0,
                  id: 'call_smoke_async_1',
                  type: 'function',
                  function: {
                    name: 'start_delegation',
                    arguments: JSON.stringify({ role: 'researcher', goal: '后台调研任务', title: '异步调研' }),
                  },
                },
              ],
            },
            'tool_calls',
          );
          return;
        }
        if (isMain && latestUser.includes('慢任务')) {
          setTimeout(() => send({ role: 'assistant', content: '慢任务完成' }), 900);
          return;
        }
        if (latestUser.includes('排队提问')) {
          send({ role: 'assistant', content: '排队回复完成' });
          return;
        }
        send({ role: 'assistant', content: '流式回复完成' });
      });
    });
    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port }));
  });
}

const mock = await startMockModel();
const DEBUG_PORT = 9333;
const DEV_PORT = 5199;
const server = await createServer({ root, server: { port: DEV_PORT, strictPort: true }, logLevel: 'error' });
await server.listen();
await buildElectron();

const env = {
  ...process.env,
  USERPROFILE: homeDir,
  HOME: homeDir,
  TINYCODER_DEV_URL: `http://localhost:${DEV_PORT}`,
  TINYCODER_DEV_ORIGIN: `http://localhost:${DEV_PORT}`,
  TINYCODER_PYTHON: process.env.TINYCODER_PYTHON || 'python',
  TINYCODER_PROJECT_ROOT: repoRoot,
  TINYCODER_USER_DATA_DIR: userDataDir,
  ELECTRON_DISABLE_SECURITY_WARNINGS: 'true',
};
for (const key of ['DEEPSEEK_API_KEY', 'DEEPSEEK_API_URL', 'TAVILY_API_KEY']) delete env[key];

const child = spawn(electronPath, ['.', `--remote-debugging-port=${DEBUG_PORT}`], {
  cwd: root,
  env,
  stdio: ['ignore', 'pipe', 'pipe'],
});
let logs = '';
child.stdout.on('data', (d) => (logs += d));
child.stderr.on('data', (d) => (logs += d));

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function listTargets() {
  for (let i = 0; i < 80; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`);
      const list = await res.json();
      const pages = list.filter((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      if (pages.length) return pages;
    } catch {
      // retry
    }
    await sleep(250);
  }
  throw new Error('CDP endpoint not ready');
}

async function cdp(wsUrl, expression) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });
  const result = await new Promise((resolve, reject) => {
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id === 1) resolve(msg.result);
    };
    ws.onerror = reject;
    ws.send(
      JSON.stringify({
        id: 1,
        method: 'Runtime.evaluate',
        params: { expression, awaitPromise: true, returnByValue: true },
      }),
    );
  });
  ws.close();
  return result?.result?.value;
}

let failed = false;
try {
  const pages = await listTargets();
  const welcome = pages.find((p) => p.url.includes('window=welcome'));
  if (!welcome) throw new Error(`welcome target not found: ${pages.map((p) => p.url)}`);
  let welcomeText = '';
  for (let i = 0; i < 40; i++) {
    welcomeText = await cdp(welcome.webSocketDebuggerUrl, 'document.body.innerText');
    if (welcomeText && welcomeText.length > 0) break;
    await sleep(250);
  }
  console.log('WELCOME TEXT:', JSON.stringify(welcomeText.slice(0, 120)));
  if (!welcomeText.includes('TinyCoder') || !welcomeText.includes('保存并继续')) {
    throw new Error('welcome text missing expected brand/actions');
  }
  // 填写 key 并点击保存并继续
  await cdp(
    welcome.webSocketDebuggerUrl,
    `(() => {
      const input = document.querySelector('input');
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(input, 'sk-smoke-test');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      const buttons = [...document.querySelectorAll('button')];
      const save = buttons.find((b) => b.textContent.includes('保存并继续'));
      save.click();
      return true;
    })()`,
  );
  await sleep(1500);
  const after = await listTargets();
  const main = after.find((p) => p.url.includes('window=main'));
  if (!main) throw new Error(`main target not found after save: ${after.map((p) => p.url)}`);
  await sleep(1200);
  const mainText = await cdp(main.webSocketDebuggerUrl, 'document.body.innerText');
  console.log('MAIN TEXT:', JSON.stringify(mainText.slice(0, 200)));
  if (!mainText.includes('新会话') || !mainText.includes('任务计划') || !mainText.includes('设置')) {
    throw new Error('main window missing expected UI');
  }
  // 通过页面 fetch 打开工作区（令牌由主进程 webRequest 注入）
  const openResult = await cdp(
    main.webSocketDebuggerUrl,
    `(async () => {
      const info = await window.tinycoder.getWindowInfo();
      const res = await fetch(info.hostUrl + '/api/workspaces/open', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: ${JSON.stringify(workspaceDir)} }),
      });
      return { status: res.status, body: await res.json() };
    })()`,
  );
  console.log('OPEN WORKSPACE STATUS:', openResult?.status);
  if (openResult?.status !== 200 || openResult?.body?.workspace !== workspaceDir) {
    throw new Error('open workspace via renderer fetch failed: ' + JSON.stringify(openResult));
  }

  // 重新加载主窗口，让引导数据包含刚打开的工作区
  await cdp(main.webSocketDebuggerUrl, 'location.reload()');
  await sleep(1500);
  const loadedText = await cdp(main.webSocketDebuggerUrl, 'document.body.innerText');
  if (!loadedText.includes('workspace')) throw new Error('workspace not restored after reload');
  if (!loadedText.includes('新建工作区')) throw new Error('workspace tree missing new-workspace action');

  // 斜杠命令候选浮层
  await cdp(
    main.webSocketDebuggerUrl,
    `(() => {
      const ta = document.querySelector('textarea');
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
      setter.call(ta, '/');
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`,
  );
  await sleep(200);
  const slashText = await cdp(main.webSocketDebuggerUrl, 'document.body.innerText');
  if (!slashText.includes('/help') || !slashText.includes('列出全部斜杠命令') || !slashText.includes('/settings')) {
    throw new Error('slash command popup not shown');
  }

  // 清空输入，打开设置对话框并验证三标签与主题切换
  await cdp(
    main.webSocketDebuggerUrl,
    `(() => {
      const ta = document.querySelector('textarea');
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
      setter.call(ta, '');
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === '设置');
      btn.click();
      return true;
    })()`,
  );
  await sleep(200);
  let dialogText = await cdp(main.webSocketDebuggerUrl, 'document.body.innerText');
  if (!dialogText.includes('记忆库') || !dialogText.includes('上下文') || !dialogText.includes('保存设置')) {
    throw new Error('settings dialog missing tabs');
  }
  await cdp(
    main.webSocketDebuggerUrl,
    `(() => {
      const select = [...document.querySelectorAll('select')].find((s) => [...s.options].some((o) => o.value === 'dark'));
      const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
      setter.call(select, 'dark');
      select.dispatchEvent(new Event('change', { bubbles: true }));
      const save = [...document.querySelectorAll('button')].find((b) => b.textContent.includes('保存设置'));
      save.click();
      return true;
    })()`,
  );
  await sleep(600);
  const isDark = await cdp(main.webSocketDebuggerUrl, 'document.documentElement.classList.contains("dark")');
  if (!isDark) throw new Error('theme did not switch to dark');

  // 用本地 mock 模型跑一轮真实流式对话（验证 SSE、流式渲染、持久化）
  const mockedStatus = await cdp(
    main.webSocketDebuggerUrl,
    `(async () => {
      const info = await window.tinycoder.getWindowInfo();
      const res = await fetch(info.hostUrl + '/api/settings', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: 'sk-mock', api_url: 'http://127.0.0.1:${mock.port}/v1', model_name: 'deepseek-chat', approval_mode: 'ask' }),
      });
      return res.status;
    })()`,
  );
  if (mockedStatus !== 200) throw new Error('mock settings not saved');
  await cdp(main.webSocketDebuggerUrl, 'location.reload()');
  await sleep(1500);
  const selectorInfo = await cdp(
    main.webSocketDebuggerUrl,
    `(() => {
      const modelSel = document.querySelector('select[title="模型配置（切换后下一次运行生效）"]');
      const reasonSel = document.querySelector('select[title="当前模型的推理强度"]');
      return {
        models: modelSel ? [...modelSel.options].map((o) => o.textContent || '') : [],
        reasons: reasonSel ? [...reasonSel.options].map((o) => o.textContent || '') : [],
      };
    })()`,
  );
  if (!selectorInfo?.models?.includes('deepseek-chat')) {
    throw new Error('composer model profile selector missing configured model: ' + JSON.stringify(selectorInfo));
  }
  for (const label of ['默认', '低', '中', '高']) {
    if (!selectorInfo?.reasons?.includes(label)) {
      throw new Error('composer reasoning selector missing level: ' + label);
    }
  }

  async function sendText(text) {
    await cdp(
      main.webSocketDebuggerUrl,
      `(() => {
        const ta = document.querySelector('textarea');
        const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(ta, ${JSON.stringify(text)});
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        return true;
      })()`,
    );
    await sleep(150);
    await cdp(
      main.webSocketDebuggerUrl,
      `(() => {
        const btn = document.querySelector('button[title="发送"]');
        btn.click();
        return true;
      })()`,
    );
  }

  async function waitForText(expected, timeoutMs = 12000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const text = await cdp(main.webSocketDebuggerUrl, 'document.body.innerText');
      if (text.includes(expected)) return text;
      await sleep(250);
    }
    throw new Error(`等待文本超时: ${expected}`);
  }

  async function queueText(text) {
    await cdp(
      main.webSocketDebuggerUrl,
      `(() => {
        const ta = document.querySelector('textarea');
        const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(ta, ${JSON.stringify(text)});
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        return true;
      })()`,
    );
    await sleep(80);
    await cdp(
      main.webSocketDebuggerUrl,
      `(() => {
        const ta = document.querySelector('textarea');
        ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true, cancelable: true }));
        return true;
      })()`,
    );
  }

  await sendText('你好');
  const streamed = await waitForText('流式回复完成');
  if (!streamed.includes('你好')) throw new Error('user message missing after send');

  // 激活运行中继续输入：Enter 排队，出现排队标记，随后依次处理
  await sendText('慢任务');
  await waitForText('生成中', 4000);
  await queueText('排队提问');
  await waitForText('排队中', 2000);
  await waitForText('慢任务完成', 6000);
  const queuedDone = await waitForText('排队回复完成', 6000);
  if (!queuedDone.includes('排队提问')) throw new Error('queued message missing after processing');

  // 异步委派完成通知自动唤醒主循环并打印汇总回复（无新用户消息）
  await sendText('异步任务');
  const asyncReply = await waitForText('后台任务已汇总', 8000);
  if (!asyncReply.includes('已派发异步任务')) throw new Error('async delegation dispatch text missing');

  // 四态任务计划：失败状态实时刷新到右侧面板
  await sendText('做个计划');
  const todoText = await waitForText('计划已更新', 6000);
  await waitForText('失败 1', 4000);
  const panelText = await cdp(main.webSocketDebuggerUrl, 'document.body.innerText');
  if (!todoText.includes('计划已更新') || !panelText.includes('×')) {
    throw new Error('failed todo status not rendered in task plan panel');
  }

  // 审批弹窗：危险工具 write_file
  await sendText('写文件');
  const approvalText = await waitForText('审批请求');
  if (!approvalText.includes('write_file') || !approvalText.includes('smoke.txt')) {
    throw new Error('approval dialog missing tool/preview info');
  }
  const delegationText = await cdp(
    main.webSocketDebuggerUrl,
    `(() => {
      const els = [...document.querySelectorAll('[data-delegation-task]')];
      return els.map((el) => el.innerText).join(' | ');
    })()`,
  );
  if (!delegationText || !delegationText.includes('implementer')) {
    throw new Error('delegation card missing while waiting for approval: ' + JSON.stringify(delegationText));
  }
  await cdp(
    main.webSocketDebuggerUrl,
    `(() => {
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === '允许');
      btn.click();
      return true;
    })()`,
  );
  // 审批通过后由 implementer 子Agent执行 write_file：等待文件落盘
  const written = path.join(workspaceDir, 'smoke.txt');
  const writeDeadline = Date.now() + 8000;
  while (Date.now() < writeDeadline && (!fs.existsSync(written) || fs.readFileSync(written, 'utf-8') !== '来自mock')) {
    await sleep(100);
  }
  if (!fs.existsSync(written) || fs.readFileSync(written, 'utf-8') !== '来自mock') {
    throw new Error('approved write_file did not execute');
  }
  let cardDone = '';
  const cardDeadline = Date.now() + 6000;
  while (Date.now() < cardDeadline) {
    cardDone = await cdp(
      main.webSocketDebuggerUrl,
      `(() => {
        const els = [...document.querySelectorAll('[data-delegation-task]')];
        return els.map((el) => el.innerText).join(' | ');
      })()`,
    );
    if (cardDone && (cardDone.includes('已完成') || cardDone.includes('已收到'))) break;
    await sleep(150);
  }
  if (!cardDone || !cardDone.includes('implementer')) {
    throw new Error('delegation card did not render completed state: ' + JSON.stringify(cardDone));
  }
  console.log('SMOKE OK');
} catch (err) {
  failed = true;
  console.error('SMOKE FAILED:', err);
} finally {
  child.kill();
  await sleep(500);
  try {
    if (process.platform === 'win32' && child.pid) {
      spawn('taskkill', ['/pid', String(child.pid), '/T', '/F']);
    }
  } catch {
    // ignore
  }
  await server.close();
  mock.server.close();
  if (failed) {
    console.error('ELECTRON LOGS:\n', logs.slice(-3000));
    try {
      const logFile = path.join(userDataDir, 'logs', 'host.log');
      if (fs.existsSync(logFile)) console.error('HOST LOG:\n', fs.readFileSync(logFile, 'utf-8').slice(-2000));
    } catch {
      // ignore
    }
  }
  process.exit(failed ? 1 : 0);
}

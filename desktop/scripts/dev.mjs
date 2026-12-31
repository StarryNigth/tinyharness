import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import electronPath from 'electron';
import { buildElectron } from './build-electron.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(root, '..');

const server = await createServer({ root, server: { port: 5173, strictPort: true } });
await server.listen();
await buildElectron();

const env = {
  ...process.env,
  TINYCODER_DEV_URL: 'http://localhost:5173',
  TINYCODER_PYTHON: process.env.TINYCODER_PYTHON || 'python',
  TINYCODER_PROJECT_ROOT: repoRoot,
  ELECTRON_DISABLE_SECURITY_WARNINGS: 'true',
};

const child = spawn(electronPath, ['.'], { cwd: root, env, stdio: 'inherit' });
child.on('close', async (code) => {
  await server.close();
  process.exit(code ?? 0);
});

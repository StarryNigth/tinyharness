// 构建 Windows NSIS 安装包：renderer/electron 构建 -> PyInstaller Host -> electron-builder。
// 若本机 Electron 缓存里已有对应版本 zip（npm install 时下载过），直接作为 electronDist 传给
// electron-builder，避免重复下载；否则由 electron-builder 按 electron-builder.yml 的 mirror 下载。
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const npmCmd = process.platform === 'win32' ? 'npm.cmd' : 'npm';

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: options.cwd || root,
    env: options.env || process.env,
    stdio: 'inherit',
    shell: process.platform === 'win32',
  });
  if (result.status !== 0) {
    process.exit(result.status ?? 1);
  }
}

function findCachedElectronZip() {
  if (process.env.ELECTRON_DIST && fs.existsSync(process.env.ELECTRON_DIST)) return process.env.ELECTRON_DIST;
  const electronPkg = JSON.parse(fs.readFileSync(path.join(root, 'node_modules', 'electron', 'package.json'), 'utf-8'));
  const arch = process.env.npm_config_arch || process.arch;
  const fileName = `electron-v${electronPkg.version}-win32-${arch}.zip`;
  const candidates = [];
  if (process.platform === 'win32' && process.env.LOCALAPPDATA) {
    candidates.push(path.join(process.env.LOCALAPPDATA, 'electron', 'Cache'));
  }
  candidates.push(path.join(os.homedir(), '.cache', 'electron'), path.join(os.homedir(), 'Library', 'Caches', 'electron'));
  for (const cacheRoot of candidates) {
    if (!fs.existsSync(cacheRoot)) continue;
    for (const entry of fs.readdirSync(cacheRoot, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const candidate = path.join(cacheRoot, entry.name, fileName);
      if (fs.existsSync(candidate)) return candidate;
    }
  }
  return null;
}

if (!process.argv.includes('--skip-build')) {
  run(npmCmd, ['run', 'build']);
  run(npmCmd, ['run', 'dist:host']);
}

const zip = findCachedElectronZip();
const builderCli = path.join(root, 'node_modules', 'electron-builder', 'cli.js');
const args = [builderCli, '--win', 'nsis'];
if (zip) {
  console.log('Using cached Electron zip:', zip);
  args.push(`-c.electronDist=${zip}`);
}
const env = {
  ...process.env,
  ELECTRON_BUILDER_BINARIES_MIRROR:
    process.env.ELECTRON_BUILDER_BINARIES_MIRROR || 'https://npmmirror.com/mirrors/electron-builder-binaries/',
};
run(process.execPath, args, { env });
console.log('Installer written to', path.join(root, 'release'));

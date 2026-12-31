import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(root, '..');
const python = process.env.TINYCODER_PYTHON || 'python';

const result = spawnSync(python, [path.join(repoRoot, 'host', 'build.py')], {
  cwd: repoRoot,
  stdio: 'inherit',
});
if (result.status !== 0) {
  process.exit(result.status ?? 1);
}

const exe = path.join(root, 'resources', 'host', 'tinycoder-host', process.platform === 'win32' ? 'tinycoder-host.exe' : 'tinycoder-host');
if (!fs.existsSync(exe)) {
  console.error('Host build output missing:', exe);
  process.exit(1);
}
console.log('Host executable ready:', exe);

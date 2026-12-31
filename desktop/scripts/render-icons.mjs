// 将绿色像素头像重绘为矢量 SVG 并导出 PNG / ICO 图标（纯 Node，无外部依赖）。
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..');

const GREENS = ['#2f6b30', '#3a7d36', '#478f3f', '#55a049', '#63b056', '#70bd62'];
const BORDER = ['#245a28', '#2c692f', '#347535', '#3d7f39'];
const FACE = '#17351c';
const FACE_EDGE = '#102512';
const SIZE = 10;

function baseColor(x, y) {
  const edge = x === 0 || y === 0 || x === SIZE - 1 || y === SIZE - 1;
  if (edge) return BORDER[(x * 3 + y * 5) % BORDER.length];
  return GREENS[(x * 7 + y * 11 + x * y * 3) % GREENS.length];
}

const FACE_CELLS = new Set();
for (const [x, y] of [
  // 眼睛 2x2
  [2, 2], [3, 2], [2, 3], [3, 3],
  [6, 2], [7, 2], [6, 3], [7, 3],
  // 嘴部：中央竖条 + 两侧 + 底部两条腿
  [4, 5], [5, 5],
  [3, 6], [4, 6], [5, 6], [6, 6],
  [3, 7], [4, 7], [5, 7], [6, 7],
  [3, 8], [6, 8],
]) {
  FACE_CELLS.add(`${x},${y}`);
}

function colorAt(x, y) {
  if (FACE_CELLS.has(`${x},${y}`)) {
    const nearEdge = x === 3 || y === 8;
    return nearEdge ? FACE_EDGE : FACE;
  }
  return baseColor(x, y);
}

function buildSvg() {
  const rects = [];
  for (let y = 0; y < SIZE; y++) {
    for (let x = 0; x < SIZE; x++) {
      rects.push(`<rect x="${x}" y="${y}" width="1" height="1" fill="${colorAt(x, y)}"/>`);
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${SIZE} ${SIZE}" width="128" height="128" shape-rendering="crispEdges">
${rects.join('\n')}
</svg>
`;
}

function hexToRgba(hex) {
  return [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16), 255];
}

function renderPixels(size) {
  const pixels = Buffer.alloc(size * size * 4);
  for (let py = 0; py < size; py++) {
    for (let px = 0; px < size; px++) {
      const cx = Math.min(SIZE - 1, Math.floor((px * SIZE) / size));
      const cy = Math.min(SIZE - 1, Math.floor((py * SIZE) / size));
      const [r, g, b, a] = hexToRgba(colorAt(cx, cy));
      const idx = (py * size + px) * 4;
      pixels[idx] = r;
      pixels[idx + 1] = g;
      pixels[idx + 2] = b;
      pixels[idx + 3] = a;
    }
  }
  return pixels;
}

// ---- PNG 编码 ----
const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, 'ascii');
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([len, typeBuf, data, crc]);
}

function encodePng(size) {
  const pixels = renderPixels(size);
  const raw = Buffer.alloc((size * 4 + 1) * size);
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0;
    pixels.copy(raw, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4);
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk('IHDR', ihdr),
    chunk('IDAT', zlib.deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

function encodeIco(sizes) {
  const pngs = sizes.map((s) => encodePng(s));
  const header = Buffer.alloc(6);
  header.writeUInt16LE(0, 0);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(sizes.length, 4);
  const entries = [];
  let offset = 6 + 16 * sizes.length;
  sizes.forEach((s, i) => {
    const entry = Buffer.alloc(16);
    entry[0] = s >= 256 ? 0 : s;
    entry[1] = s >= 256 ? 0 : s;
    entry[2] = 0;
    entry[3] = 0;
    entry.writeUInt16LE(1, 4);
    entry.writeUInt16LE(32, 6);
    entry.writeUInt32LE(pngs[i].length, 8);
    entry.writeUInt32LE(offset, 12);
    offset += pngs[i].length;
    entries.push(entry);
  });
  return Buffer.concat([header, ...entries, ...pngs]);
}

function writeOut(relPath, data) {
  const target = path.join(ROOT, relPath);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, data);
  console.log('wrote', relPath);
}

const svg = buildSvg();
writeOut('resources/logo.svg', svg);
writeOut('src/assets/logo.svg', svg);
writeOut('resources/icon.png', encodePng(256));
writeOut('resources/icon.ico', encodeIco([16, 24, 32, 48, 64, 128, 256]));
writeOut('build/icon.ico', encodeIco([16, 24, 32, 48, 64, 128, 256]));
writeOut('resources/tray.ico', encodeIco([16, 20, 24, 32, 40, 48, 64]));

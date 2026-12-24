/// <reference types="node" />
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { resolve } from 'node:path';
import { inflateSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';

const ROOT = resolve(process.cwd(), '..');
const CANONICAL = resolve(ROOT, 'assets/brand');
const PUBLIC = resolve(ROOT, 'frontend/public');
const FRONTEND_SRC = resolve(ROOT, 'frontend/src');

const sha256 = (path: string): string =>
  createHash('sha256').update(readFileSync(path)).digest('hex');

// Exact approved kit files vendored on 2026-12-16. Pins the approved matte 3D
// PNG renders against accidental edits while keeping the test self-contained
// (no dependency on an untracked sibling checkout).
const APPROVED_SHA256: Record<string, string> = {
  'apple-touch-icon.png': 'c3510ea8cd7ba6b7dd40e701ad489919c03c30e9d2f0d3dcea9839f58b3b1a35',
  'favicon.ico': '9098efee00cadd8c27ffe5ced66c6c3a2460f9b3abdc2a34035016f752d778b5',
  'icon-512.png': 'e167b9a740d2c52b47c163ed76bf4da3b3dd6c652ba2cbd0e6bda63700a2f6da',
};

const CANONICAL_FILES = [
  'apple-touch-icon.png',
  'favicon.ico',
  'icon-16.png',
  'icon-192.png',
  'icon-32.png',
  'icon-512.png',
].sort();

const PUBLIC_BRAND_FILES = [
  'apple-touch-icon.png',
  'favicon.ico',
  'icon-16.png',
  'icon-32.png',
  'icon.png',
  'pwa-192-maskable.png',
  'pwa-192.png',
  'pwa-512-maskable.png',
  'pwa-512.png',
].sort();

type PngInfo = {
  width: number;
  height: number;
  bitDepth: number;
  colorType: number;
  interlace: number;
  channels: number;
};

function parsePng(buffer: Buffer): PngInfo {
  const signature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  expect(buffer.subarray(0, 8).equals(signature)).toBe(true);
  expect(buffer.subarray(12, 16).toString('ascii')).toBe('IHDR');
  const width = buffer.readUInt32BE(16);
  const height = buffer.readUInt32BE(20);
  const bitDepth = buffer[24];
  const colorType = buffer[25];
  const interlace = buffer[28];
  const channels = colorType === 6 ? 4 : colorType === 2 ? 3 : 0;
  expect(channels).toBeGreaterThan(0);
  return { width, height, bitDepth, colorType, interlace, channels };
}

function paeth(a: number, b: number, c: number): number {
  const p = a + b - c;
  const pa = Math.abs(p - a);
  const pb = Math.abs(p - b);
  const pc = Math.abs(p - c);
  if (pa <= pb && pa <= pc) return a;
  if (pb <= pc) return b;
  return c;
}

function decodePng(buffer: Buffer): { info: PngInfo; pixels: Buffer } {
  const info = parsePng(buffer);
  expect(info.bitDepth).toBe(8);
  expect(info.interlace).toBe(0);
  const idat: Buffer[] = [];
  let offset = 8;
  while (offset < buffer.length) {
    const length = buffer.readUInt32BE(offset);
    const type = buffer.subarray(offset + 4, offset + 8).toString('ascii');
    const data = buffer.subarray(offset + 8, offset + 8 + length);
    if (type === 'IDAT') idat.push(data);
    offset += 12 + length;
  }
  const raw = inflateSync(Buffer.concat(idat));
  const bpp = info.channels;
  const stride = info.width * bpp;
  expect(raw.length).toBe(info.height * (stride + 1));
  const out = Buffer.alloc(info.height * stride);
  let pos = 0;
  for (let y = 0; y < info.height; y += 1) {
    const filter = raw[pos];
    pos += 1;
    const rowStart = y * stride;
    const prevStart = (y - 1) * stride;
    for (let x = 0; x < stride; x += 1) {
      const rawByte = raw[pos];
      pos += 1;
      const left = x >= bpp ? out[rowStart + x - bpp] : 0;
      const up = y > 0 ? out[prevStart + x] : 0;
      const upLeft = y > 0 && x >= bpp ? out[prevStart + x - bpp] : 0;
      let value: number;
      if (filter === 0) value = rawByte;
      else if (filter === 1) value = rawByte + left;
      else if (filter === 2) value = rawByte + up;
      else if (filter === 3) value = rawByte + Math.floor((left + up) / 2);
      else if (filter === 4) value = rawByte + paeth(left, up, upLeft);
      else throw new Error(`unsupported PNG filter ${filter}`);
      out[rowStart + x] = value & 0xff;
    }
  }
  return { info, pixels: out };
}

function rgbAt(decoded: { info: PngInfo; pixels: Buffer }, x: number, y: number): [number, number, number] {
  const offset = (y * decoded.info.width + x) * decoded.info.channels;
  return [
    decoded.pixels[offset],
    decoded.pixels[offset + 1],
    decoded.pixels[offset + 2],
  ];
}

function alphaAt(decoded: { info: PngInfo; pixels: Buffer }, x: number, y: number): number {
  const offset = (y * decoded.info.width + x) * decoded.info.channels;
  return decoded.pixels[offset + 3];
}

function listFiles(dir: string, suffix?: string): string[] {
  const out: string[] = [];
  const walk = (current: string, relPrefix: string) => {
    for (const entry of readdirSync(current)) {
      const full = resolve(current, entry);
      const rel = relPrefix ? `${relPrefix}/${entry}` : entry;
      if (statSync(full).isDirectory()) {
        walk(full, rel);
      } else if (!suffix || entry.endsWith(suffix)) {
        out.push(rel);
      }
    }
  };
  if (existsSync(dir)) walk(dir, '');
  return out.sort();
}

describe('brand assets', () => {
  it('vendors the exact approved canonical PNG renders', () => {
    for (const [name, expected] of Object.entries(APPROVED_SHA256)) {
      const path = resolve(CANONICAL, name);
      expect(existsSync(path), `missing canonical ${name}`).toBe(true);
      expect(sha256(path), `canonical ${name} sha256`).toBe(expected);
    }
  });

  it('keeps only raster canonical/public brand files and no SVG logos', () => {
    expect(listFiles(CANONICAL).filter((f) => !f.endsWith('.png') && !f.endsWith('.ico'))).toEqual([]);
    expect(listFiles(CANONICAL)).toEqual(CANONICAL_FILES);
    for (const file of PUBLIC_BRAND_FILES) {
      expect(existsSync(resolve(PUBLIC, file)), `missing public brand asset ${file}`).toBe(true);
    }
    for (const name of ['icon.svg', 'icon-light.svg', 'icon-light.png']) {
      expect(existsSync(resolve(CANONICAL, name)), `stale canonical ${name}`).toBe(false);
      expect(existsSync(resolve(PUBLIC, name)), `stale public ${name}`).toBe(false);
    }
    expect(listFiles(CANONICAL, '.svg'), 'no SVG under assets/brand').toEqual([]);
    expect(listFiles(PUBLIC, '.svg'), 'no SVG under frontend/public').toEqual([]);
    expect(existsSync(resolve(ROOT, 'assets/brand/icon-light.png'))).toBe(false);
  });

  it('keeps copied frontend/public files byte-identical to canonical assets', () => {
    const pairs: Array<[string, string]> = [
      ['favicon.ico', 'favicon.ico'],
      ['apple-touch-icon.png', 'apple-touch-icon.png'],
      ['icon-512.png', 'pwa-512.png'],
      ['icon-192.png', 'icon.png'],
      ['icon-32.png', 'icon-32.png'],
      ['icon-16.png', 'icon-16.png'],
    ];
    for (const [source, target] of pairs) {
      const canonical = readFileSync(resolve(CANONICAL, source));
      const derived = readFileSync(resolve(PUBLIC, target));
      expect(derived.equals(canonical), `frontend/public/${target} === assets/brand/${source}`).toBe(true);
    }
  });

  it('ships transparent raster icons with valid dimensions and modes', () => {
    const rasterIcons = [
      ['icon-16.png', CANONICAL, 16],
      ['icon-32.png', CANONICAL, 32],
      ['icon-192.png', CANONICAL, 192],
      ['icon.png', PUBLIC, 192],
      ['pwa-192.png', PUBLIC, 192],
      ['pwa-512.png', PUBLIC, 512],
    ] as const;
    for (const [name, dir, size] of rasterIcons) {
      const decoded = decodePng(readFileSync(resolve(dir, name)));
      expect(decoded.info.width, `${name} width`).toBe(size);
      expect(decoded.info.height, `${name} height`).toBe(size);
      expect(decoded.info.colorType, `${name} RGBA`).toBe(6);
      expect(alphaAt(decoded, 0, 0), `${name} corner transparent`).toBe(0);
      expect(alphaAt(decoded, size / 2, size / 2), `${name} center opaque`).toBeGreaterThan(0);
    }
  });

  it('derives opaque maskable icons on approved navy within the safe circle', () => {
    const bg: [number, number, number] = [0x14, 0x2e, 0x50];
    for (const [name, size] of [
      ['pwa-192-maskable.png', 192],
      ['pwa-512-maskable.png', 512],
    ] as const) {
      const decoded = decodePng(readFileSync(resolve(PUBLIC, name)));
      expect(decoded.info.width).toBe(size);
      expect(decoded.info.height).toBe(size);
      // RGB (no alpha channel) = opaque icon.
      expect(decoded.info.colorType).toBe(2);
      expect(decoded.info.channels).toBe(3);
      for (const [x, y] of [[0, 0], [size - 1, 0], [0, size - 1], [size - 1, size - 1]] as const) {
        expect(rgbAt(decoded, x, y)).toEqual(bg);
      }
      let nonBackground = 0;
      let maxRadius = 0;
      for (let y = 0; y < size; y += 1) {
        for (let x = 0; x < size; x += 1) {
          const [r, g, b] = rgbAt(decoded, x, y);
          if (r === bg[0] && g === bg[1] && b === bg[2]) continue;
          nonBackground += 1;
          const dx = x + 0.5 - size / 2;
          const dy = y + 0.5 - size / 2;
          maxRadius = Math.max(maxRadius, Math.hypot(dx, dy));
        }
      }
      expect(nonBackground, `${name}: mark pixels`).toBeGreaterThan(size);
      // Maskable safe zone: central circle of radius 40% of the canvas.
      expect(maxRadius / size, `${name}: artwork inside safe circle`).toBeLessThanOrEqual(0.4);
    }
  });

  it('wires valid manifest, HTML, sync and raster-only UI paths', () => {
    const viteConfig = readFileSync(resolve(ROOT, 'frontend/vite.config.ts'), 'utf8');
    const indexHtml = readFileSync(resolve(ROOT, 'frontend/index.html'), 'utf8');

    const icons = [
      { src: 'pwa-192.png', size: 192, purpose: null },
      { src: 'pwa-512.png', size: 512, purpose: null },
      { src: 'pwa-192-maskable.png', size: 192, purpose: 'maskable' },
      { src: 'pwa-512-maskable.png', size: 512, purpose: 'maskable' },
    ] as const;
    for (const icon of icons) {
      const path = resolve(PUBLIC, icon.src);
      expect(existsSync(path), `manifest icon ${icon.src} exists`).toBe(true);
      const decoded = parsePng(readFileSync(path));
      expect([decoded.width, decoded.height]).toEqual([icon.size, icon.size]);
      const escaped = icon.src.replace(/\./g, '\\.');
      const purposePart = icon.purpose ? `,\\s*purpose:\\s*'${icon.purpose}'` : '';
      const pattern = new RegExp(
        `\\{\\s*src:\\s*'${escaped}'\\s*,\\s*sizes:\\s*'${icon.size}x${icon.size}'\\s*,\\s*type:\\s*'image/png'${purposePart}\\s*\\}`,
        's',
      );
      expect(viteConfig, `manifest entry for ${icon.src}`).toMatch(pattern);
    }

    const includeMatch = /includeAssets:\s*\[([^\]]*)\]/.exec(viteConfig);
    expect(includeMatch, 'includeAssets in vite.config.ts').not.toBeNull();
    for (const asset of ['favicon.ico', 'icon.png', 'icon-32.png', 'icon-16.png', 'apple-touch-icon.png']) {
      expect(includeMatch?.[1], `includeAssets has ${asset}`).toContain(`'${asset}'`);
    }
    expect(includeMatch?.[1]).not.toContain('icon.svg');
    expect(includeMatch?.[1]).not.toContain('icon-light.svg');
    expect(viteConfig).toMatch(/theme_color:\s*'#142e50'/);
    expect(viteConfig).not.toMatch(/theme_color:\s*'#3b82f6'/);

    expect(indexHtml).toMatch(/<link rel="icon" type="image\/png" sizes="32x32" href="\/icon-32\.png" \/>/);
    expect(indexHtml).toMatch(/<link rel="icon" type="image\/png" sizes="16x16" href="\/icon-16\.png" \/>/);
    expect(indexHtml).toMatch(/<link rel="icon" type="image\/x-icon" href="\/favicon\.ico" sizes="32x32" \/>/);
    expect(indexHtml).toMatch(/<link rel="apple-touch-icon" href="\/apple-touch-icon\.png" \/>/);
    expect(indexHtml).toMatch(/<meta name="theme-color" content="#142e50" \/>/);
    expect(indexHtml).not.toMatch(/icon\.svg|icon-light\.svg/);
    for (const href of ['/icon-32.png', '/icon-16.png', '/favicon.ico', '/apple-touch-icon.png']) {
      expect(existsSync(resolve(PUBLIC, href.slice(1))), `public file for ${href}`).toBe(true);
    }
    expect(indexHtml).not.toMatch(/theme-color" content="#3b82f6"/);

    const uiFiles = [
      'pages/Auth/Login.tsx',
      'pages/Auth/Setup.tsx',
      'pages/Dashboard/Dashboard.tsx',
      'components/layout/Header.tsx',
      'components/layout/Sidebar.tsx',
      'components/notifications/NotificationSettings.tsx',
      'services/nativeNotificationService.ts',
      'sw.ts',
    ];
    for (const rel of uiFiles) {
      const source = readFileSync(resolve(FRONTEND_SRC, rel), 'utf8');
      expect(source, `${rel}: no icon.svg reference`).not.toContain('/icon.svg');
      expect(source, `${rel}: no icon-light.svg reference`).not.toContain('/icon-light.svg');
      expect(source, `${rel}: uses /icon.png`).toContain('/icon.png');
    }

    const serveJson = JSON.parse(readFileSync(resolve(PUBLIC, 'serve.json'), 'utf8')) as {
      headers: Array<{ headers: Array<{ key: string; value: string }> }>;
    };
    const csp = serveJson.headers[0].headers.find((h) => h.key === 'Content-Security-Policy')?.value ?? '';
    expect(csp).toContain("default-src 'self'");
    expect(csp).not.toMatch(/https?:\/\//);

    expect(existsSync(resolve(ROOT, 'scripts/sync-brand.sh'))).toBe(true);
    expect(existsSync(resolve(ROOT, 'scripts/gen-brand-pwa.py'))).toBe(true);
  });

  it('documents PNG-only brand assets in docs/CHANGELOG/README', () => {
    const readme = readFileSync(resolve(ROOT, 'README.md'), 'utf8');
    const devDoc = readFileSync(resolve(ROOT, 'docs/dev/development.md'), 'utf8');
    const changelog = readFileSync(resolve(ROOT, 'CHANGELOG.md'), 'utf8');

    expect(readme).toContain('frontend/public/icon.png');
    expect(readme).not.toMatch(/frontend\/public\/icon\.svg|health-light\.svg|logos\/[a-z]+\.svg/);
    expect(readme).toContain('https://neuronection.com/logos/health.png?v=4');
    expect(readme).toContain('https://neuronection.com/logos/career.png?v=4');
    expect(readme).toContain('https://neuronection.com/logos/study.png?v=4');
    expect(readme).toContain('https://neuronection.com/logos/desktop.png?v=4');
    expect(devDoc).toContain('approved matte 3D PNG renders');
    expect(devDoc).not.toMatch(/icon\.svg|icon-light\.svg/);
    // The brand-kit rollout note lives in the release section once cut, so
    // pin the note itself rather than assuming it is still under Unreleased.
    const brandNoteStart = changelog.indexOf('**Approved Neuronection brand kit rollout (matte 3D PNG renders).**');
    expect(brandNoteStart).toBeGreaterThan(-1);
    const nextEntry = changelog.indexOf('\n- **', brandNoteStart + 1);
    const brandNote = changelog.slice(brandNoteStart, nextEntry === -1 ? undefined : nextEntry);
    expect(brandNote).toContain('matte 3D PNG');
    expect(brandNote).not.toMatch(/icon\.svg|icon-light\.svg|icon-light\.png/);
  });
});

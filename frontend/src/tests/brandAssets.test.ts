/// <reference types="node" />
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { inflateSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';

const ROOT = resolve(process.cwd(), '..');
const CANONICAL = resolve(ROOT, 'assets/brand');
const PUBLIC = resolve(ROOT, 'frontend/public');

const sha256 = (path: string): string =>
  createHash('sha256').update(readFileSync(path)).digest('hex');

// Exact approved kit files vendored on 2026-12-16. Pins the canonical copy
// against accidental edits while keeping the test self-contained (no
// dependency on an untracked sibling checkout).
const APPROVED_SHA256: Record<string, string> = {
  'apple-touch-icon.png': 'c3510ea8cd7ba6b7dd40e701ad489919c03c30e9d2f0d3dcea9839f58b3b1a35',
  'favicon.ico': '9098efee00cadd8c27ffe5ced66c6c3a2460f9b3abdc2a34035016f752d778b5',
  'icon-512.png': 'e167b9a740d2c52b47c163ed76bf4da3b3dd6c652ba2cbd0e6bda63700a2f6da',
  'icon-light.svg': '0aba0f1b9bcf0c8dd05fc4d0669b26705bdc6332a4ca8a0bbbec72098ee283e8',
  'icon.svg': '12c3800b84cf57b5ad7b744eda15f669f62d5306e37e4d9bffdbd075e9871afa',
};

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

function assertSelfContainedSvg(text: string, label: string): void {
  expect(text.trimStart().startsWith('<svg'), `${label}: root <svg>`).toBe(true);
  expect(text, `${label}: xmlns`).toMatch(/\bxmlns="http:\/\/www\.w3\.org\/2000\/svg"/);
  expect(text, `${label}: viewBox`).toMatch(/\bviewBox="/);
  expect(text, `${label}: no script`).not.toMatch(/<script\b/i);
  expect(text, `${label}: no foreignObject`).not.toMatch(/<foreignObject\b/i);
  expect(text, `${label}: no doctype/entity`).not.toMatch(/<!DOCTYPE|<!ENTITY/i);
  expect(text, `${label}: no javascript URL`).not.toMatch(/javascript:/i);
  expect(text, `${label}: no external href/src`).not.toMatch(
    /(?:href|src)\s*=\s*["']\s*(?:https?:)?\/\//i,
  );
  expect(text, `${label}: no external css url()`).not.toMatch(
    /url\(\s*["']?\s*(?:https?:)?\/\//i,
  );
  expect(text, `${label}: no embedded raster image`).not.toMatch(/<image\b/i);
  expect(text, `${label}: no inline event handlers`).not.toMatch(/\son[a-z]+\s*=/i);
}

describe('brand assets', () => {
  it('vendors the exact approved canonical kit', () => {
    for (const [name, expected] of Object.entries(APPROVED_SHA256)) {
      const path = resolve(CANONICAL, name);
      expect(existsSync(path), `missing canonical ${name}`).toBe(true);
      expect(sha256(path), `canonical ${name} sha256`).toBe(expected);
    }
  });

  it('keeps copied frontend/public files byte-identical to canonical assets', () => {
    const pairs: Array<[string, string]> = [
      ['icon.svg', 'icon.svg'],
      ['icon-light.svg', 'icon-light.svg'],
      ['favicon.ico', 'favicon.ico'],
      ['apple-touch-icon.png', 'apple-touch-icon.png'],
      ['icon-512.png', 'icon.png'],
      ['icon-512.png', 'icon-light.png'],
      ['icon-512.png', 'pwa-512.png'],
    ];
    for (const [source, target] of pairs) {
      const canonical = readFileSync(resolve(CANONICAL, source));
      const derived = readFileSync(resolve(PUBLIC, target));
      expect(derived.equals(canonical), `frontend/public/${target} === assets/brand/${source}`).toBe(true);
    }
  });

  it('derives transparent PWA icons with valid dimensions', () => {
    for (const [name, size] of [
      ['pwa-192.png', 192],
      ['pwa-512.png', 512],
    ] as const) {
      const path = resolve(PUBLIC, name);
      const decoded = decodePng(readFileSync(path));
      expect(decoded.info.width).toBe(size);
      expect(decoded.info.height).toBe(size);
      expect(decoded.info.colorType).toBe(6);
      expect(alphaAt(decoded, 0, 0)).toBe(0);
      expect(alphaAt(decoded, size / 2, size / 2)).toBeGreaterThan(0);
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

  it('wires valid manifest, HTML and sync paths', () => {
    const viteConfig = readFileSync(resolve(CANONICAL, '..', '..', 'frontend/vite.config.ts'), 'utf8');
    const indexHtml = readFileSync(resolve(CANONICAL, '..', '..', 'frontend/index.html'), 'utf8');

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
    expect(includeMatch?.[1]).toContain("'favicon.ico'");
    expect(includeMatch?.[1]).toContain("'icon.svg'");
    expect(viteConfig).toMatch(/theme_color:\s*'#142e50'/);
    expect(viteConfig).not.toMatch(/theme_color:\s*'#3b82f6'/);

    expect(indexHtml).toMatch(/<link rel="icon" type="image\/svg\+xml" href="\/icon\.svg" \/>/);
    expect(indexHtml).toMatch(/<link rel="icon" type="image\/x-icon" href="\/favicon\.ico" sizes="32x32" \/>/);
    expect(indexHtml).toMatch(/<link rel="apple-touch-icon" href="\/apple-touch-icon\.png" \/>/);
    expect(indexHtml).toMatch(/<meta name="theme-color" content="#142e50" \/>/);
    for (const href of ['/icon.svg', '/icon-light.svg', '/favicon.ico', '/apple-touch-icon.png']) {
      expect(existsSync(resolve(PUBLIC, href.slice(1))), `public file for ${href}`).toBe(true);
    }
    expect(indexHtml).not.toMatch(/theme-color" content="#3b82f6"/);

    const serveJson = JSON.parse(readFileSync(resolve(PUBLIC, 'serve.json'), 'utf8')) as {
      headers: Array<{ headers: Array<{ key: string; value: string }> }>;
    };
    const csp = serveJson.headers[0].headers.find((h) => h.key === 'Content-Security-Policy')?.value ?? '';
    expect(csp).toContain("default-src 'self'");
    expect(csp).not.toMatch(/https?:\/\//);

    expect(existsSync(resolve(ROOT, 'scripts/sync-brand.sh'))).toBe(true);
    expect(existsSync(resolve(ROOT, 'scripts/gen-brand-pwa.py'))).toBe(true);
  });

  it('keeps runtime SVGs self-contained and free of the old gradient tile', () => {
    const canonicalSvg = readFileSync(resolve(CANONICAL, 'icon.svg'), 'utf8');
    const canonicalLightSvg = readFileSync(resolve(CANONICAL, 'icon-light.svg'), 'utf8');
    const publicSvg = readFileSync(resolve(PUBLIC, 'icon.svg'), 'utf8');
    const publicLightSvg = readFileSync(resolve(PUBLIC, 'icon-light.svg'), 'utf8');

    assertSelfContainedSvg(canonicalSvg, 'assets/brand/icon.svg');
    assertSelfContainedSvg(canonicalLightSvg, 'assets/brand/icon-light.svg');
    expect(publicSvg).toBe(canonicalSvg);
    expect(publicLightSvg).toBe(canonicalLightSvg);

    const oldGradientSignatures = ['bgGrad', 'borderGrad', 'pulseGrad', '#1E293B', '#0F172A', '#8B5CF6'];
    for (const svg of [canonicalSvg, canonicalLightSvg, publicSvg, publicLightSvg]) {
      const lower = svg.toLowerCase();
      for (const signature of oldGradientSignatures) {
        expect(lower, `stale old-brand logo signature ${signature}`).not.toContain(signature.toLowerCase());
      }
    }
  });
});

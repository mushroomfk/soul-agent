import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { deflateSync } from "node:zlib";
import { pathToFileURL } from "node:url";

const QR_VENDOR_CANDIDATES = [
  path.join(
    os.homedir(),
    ".openclaw",
    "extensions",
    "openclaw-weixin",
    "node_modules",
    "qrcode-terminal",
    "vendor",
    "QRCode",
  ),
  path.join(
    "/opt/homebrew/lib/node_modules/openclaw/node_modules/qrcode-terminal/vendor/QRCode",
  ),
  path.join(
    "/usr/local/lib/node_modules/openclaw/node_modules/qrcode-terminal/vendor/QRCode",
  ),
];

async function loadQrModules() {
  for (const baseDir of QR_VENDOR_CANDIDATES) {
    const indexPath = path.join(baseDir, "index.js");
    const levelPath = path.join(baseDir, "QRErrorCorrectLevel.js");
    if (!fs.existsSync(indexPath) || !fs.existsSync(levelPath)) {
      continue;
    }

    try {
      const qrModule = await import(pathToFileURL(indexPath).href);
      const levelModule = await import(pathToFileURL(levelPath).href);
      return {
        QRCode: qrModule.default,
        QRErrorCorrectLevel: levelModule.default,
      };
    } catch (error) {
      // Try the next candidate.
    }
  }

  throw new Error("未找到 qrcode-terminal vendor 依赖，无法渲染二维码。");
}

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let i = 0; i < 256; i += 1) {
    let c = i;
    for (let k = 0; k < 8; k += 1) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[i] = c >>> 0;
  }
  return table;
})();

function crc32(buf) {
  let crc = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    crc = CRC_TABLE[(crc ^ buf[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const typeBuf = Buffer.from(type, "ascii");
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const crc = crc32(Buffer.concat([typeBuf, data]));
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc, 0);
  return Buffer.concat([len, typeBuf, data, crcBuf]);
}

function fillPixel(buf, x, y, width, r, g, b, a = 255) {
  if (x < 0 || y < 0 || x >= width) {
    return;
  }
  const idx = (y * width + x) * 4;
  if (idx < 0 || idx + 3 >= buf.length) {
    return;
  }
  buf[idx] = r;
  buf[idx + 1] = g;
  buf[idx + 2] = b;
  buf[idx + 3] = a;
}

function encodePngRgba(buffer, width, height) {
  const stride = width * 4;
  const raw = Buffer.alloc((stride + 1) * height);
  for (let row = 0; row < height; row += 1) {
    const rawOffset = row * (stride + 1);
    raw[rawOffset] = 0;
    buffer.copy(raw, rawOffset + 1, row * stride, row * stride + stride);
  }

  const compressed = deflateSync(raw);
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 6;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;

  return Buffer.concat([
    signature,
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", compressed),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

async function renderQrPngBase64(input, scale = 6, marginModules = 4) {
  const { QRCode, QRErrorCorrectLevel } = await loadQrModules();
  const qr = new QRCode(-1, QRErrorCorrectLevel.L);
  qr.addData(input);
  qr.make();

  const modules = qr.getModuleCount();
  const size = (modules + marginModules * 2) * scale;
  const buf = Buffer.alloc(size * size * 4, 255);

  for (let row = 0; row < modules; row += 1) {
    for (let col = 0; col < modules; col += 1) {
      if (!qr.isDark(row, col)) {
        continue;
      }
      const startX = (col + marginModules) * scale;
      const startY = (row + marginModules) * scale;
      for (let y = 0; y < scale; y += 1) {
        const pixelY = startY + y;
        for (let x = 0; x < scale; x += 1) {
          fillPixel(buf, startX + x, pixelY, size, 0, 0, 0, 255);
        }
      }
    }
  }

  return encodePngRgba(buf, size, size).toString("base64");
}

async function main() {
  const input = process.argv[2] || "";
  if (!input.trim()) {
    throw new Error("二维码内容为空");
  }
  const output = await renderQrPngBase64(input);
  process.stdout.write(output);
}

main().catch((error) => {
  process.stderr.write(`${String(error?.message || error)}\n`);
  process.exit(1);
});

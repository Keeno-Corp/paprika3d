// Compact POSIX ustar .tar.gz packer/reader for skills/ inside the npm package.
// The git plugin repo ships skills/ unpacked for Claude/Codex/Antigravity plugins, while the npm tarball excludes
// 638 unpacked skill files via .npmignore and ships this single skills.tar.gz archive so `npx` on Windows NTFS
// extracts ~90 files instead of 728+. Valid POSIX ustar so scripts/leak-scan.ts scans every entry in memory.
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { gunzipSync, gzipSync } from "node:zlib";

function splitUstarName(rel: string): { prefix: string; name: string } {
  const bytes = Buffer.byteLength(rel);
  if (bytes <= 100) return { prefix: "", name: rel };
  for (let i = rel.lastIndexOf("/"); i > 0; i = rel.lastIndexOf("/", i - 1)) {
    const prefix = rel.slice(0, i), name = rel.slice(i + 1);
    if (Buffer.byteLength(prefix) <= 155 && Buffer.byteLength(name) <= 100) return { prefix, name };
  }
  throw new Error(`skills-pack: path too long for POSIX ustar: ${rel}`);
}

/** Packs every regular file under `dir` (excluding OS/git noise) into a deterministic POSIX ustar .tar.gz buffer. */
export function packDirTarGz(dir: string): Buffer {
  const files = (readdirSync(dir, { recursive: true }) as string[])
    .filter(f => statSync(join(dir, f)).isFile())
    .map(f => f.replaceAll("\\", "/"))
    .filter(f => !/(^|\/)(?:\.DS_Store|\.gitignore)$/.test(f))
    .sort();
  const chunks: Buffer[] = [];
  for (const rel of files) {
    const data = readFileSync(join(dir, rel));
    const { prefix, name } = splitUstarName(rel);
    const hdr = Buffer.alloc(512);
    hdr.write(name, 0, 100, "utf8");
    hdr.write("0000644\0", 100, 8, "ascii");
    hdr.write("0000000\0", 108, 8, "ascii");
    hdr.write("0000000\0", 116, 8, "ascii");
    hdr.write(`${data.length.toString(8).padStart(11, "0")}\0`, 124, 12, "ascii");
    hdr.write("00000000000\0", 136, 12, "ascii");
    hdr.fill(0x20, 148, 156); // checksum field as spaces while summing
    hdr[156] = 0x30; // '0' regular file
    hdr.write("ustar\0", 257, 6, "ascii");
    hdr.write("00", 263, 2, "ascii");
    if (prefix) hdr.write(prefix, 345, 155, "utf8");
    let sum = 0;
    for (let i = 0; i < 512; i++) sum += hdr[i]!;
    hdr.write(`${sum.toString(8).padStart(6, "0")}\0 `, 148, 8, "ascii");
    chunks.push(hdr, data);
    const rem = data.length % 512;
    if (rem) chunks.push(Buffer.alloc(512 - rem));
  }
  chunks.push(Buffer.alloc(1024));
  return gzipSync(Buffer.concat(chunks), { level: 9 });
}

/** Reads a POSIX ustar .tar.gz archive from `file` into a path -> Buffer map. */
export function readTarGz(file: string): Map<string, Buffer> {
  const raw = gunzipSync(readFileSync(file));
  const out = new Map<string, Buffer>();
  const str = (at: number, n: number) => {
    const s = raw.subarray(at, at + n).toString("utf8");
    const z = s.indexOf("\0");
    return z < 0 ? s : s.slice(0, z);
  };
  let at = 0;
  while (at + 512 <= raw.length && raw[at]) {
    const rawSize = str(at + 124, 12).trim();
    const size = rawSize ? parseInt(rawSize, 8) : 0;
    if (!Number.isFinite(size) || size < 0 || at + 512 + size > raw.length) {
      throw new Error(`skills-pack: invalid tar entry size at offset ${at}`);
    }
    const type = String.fromCharCode(raw[at + 156] || 48);
    const prefix = str(at + 257, 5) === "ustar" && raw[at + 262] === 0 ? str(at + 345, 155) : "";
    const name = ((prefix ? `${prefix}/` : "") + str(at, 100)).replace(/^\.\//, "");
    if (name.startsWith("/") || name.split("/").includes("..")) {
      throw new Error(`skills-pack: unsafe tar entry path: ${name}`);
    }
    if (type === "0" || type === "7") out.set(name, Buffer.from(raw.subarray(at + 512, at + 512 + size)));
    at += 512 + Math.ceil(size / 512) * 512;
  }
  return out;
}

/** Extracts regular files matching `filter` (default: all) from a POSIX ustar .tar.gz archive into `destDir`. */
export function extractTarGz(file: string, destDir: string, filter?: (rel: string) => boolean): void {
  const base = resolve(destDir);
  for (const [rel, buf] of readTarGz(file)) {
    if (filter && !filter(rel)) continue;
    const target = resolve(base, rel);
    if (relative(base, target).startsWith("..")) throw new Error(`skills-pack: path escapes target: ${rel}`);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, buf);
  }
}

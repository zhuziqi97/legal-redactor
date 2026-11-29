const { createCipheriv, createDecipheriv, randomBytes, scrypt } = require('node:crypto') as typeof import('node:crypto');
const { mkdtemp, open, rm } = require('node:fs/promises') as typeof import('node:fs/promises');
const { dirname, join } = require('node:path') as typeof import('node:path');
const { ZipReader, ZipWriter, Uint8ArrayReader } = require('@zip.js/zip.js') as typeof import('@zip.js/zip.js');
const { replaceFile } = require('./replace-file.cjs') as typeof import('./replace-file.js');
const { FileZipReader } = require('./file-zip-reader.cjs') as typeof import('./file-zip-reader.js');
const stateFormat = (import('./engine/project-state.js' as string) as Promise<typeof import('../engine/project-state.js')>);

type FileHandle = import('node:fs/promises').FileHandle;
type FileEntry = import('@zip.js/zip.js').FileEntry;
type Workspace = import('../engine/workspace-types.js').Workspace;
type ProjectProtection = import('./contract.js').ProjectProtection;
type ProjectRead = { locked: true } | { state: Workspace; protection?: ProjectProtection };

const marker = Buffer.from('LRPROJ-ENC', 'ascii');
const version = 1;
const saltSize = 16;
const nonceSize = 12;
const tagSize = 16;
const saltStart = marker.length + 1;
const nonceStart = saltStart + saltSize;
const headerSize = nonceStart + nonceSize;

async function projectProtection(password: string, salt: Buffer = randomBytes(saltSize)): Promise<ProjectProtection> {
  if (!password.trim()) throw new Error('请输入项目密码。');
  const key = await new Promise<Buffer>((resolve, reject) => {
    scrypt(password, salt, 32, {N: 2 ** 17, r: 8, p: 1, maxmem: 192 * 1024 * 1024},
      (error: Error | null, derived: Buffer) => error ? reject(error) : resolve(derived));
  });
  return {salt, key};
}

// V1 stores all materials in one JSON entry. Only unusually large *expansion* is limited.
const maxEntries = 256;
const suspiciousExpansionBytes = 128 * 1024 * 1024;
const maxExpansionRatio = 512;
const zipOptions = { useWebWorkers: false };
const readError = '无法读取项目文件。请确认选择了完整的 LegalRedactor 项目。';

class UnsafeArchive extends Error {
  constructor() { super('项目文件的压缩结构异常，请重新选择项目文件或备份。'); }
}

function excessiveExpansion(compressed: number, uncompressed: number) {
  return uncompressed > suspiciousExpansionBytes && uncompressed > compressed * maxExpansionRatio;
}

async function decrypt(file: InstanceType<typeof FileZipReader>, prefix: Buffer, protection: ProjectProtection) {
  const header = prefix.subarray(0, headerSize);
  const decipher = createDecipheriv('aes-256-gcm', protection.key, header.subarray(nonceStart), { authTagLength: tagSize });
  decipher.setAAD(header);
  decipher.setAuthTag(prefix.subarray(headerSize));
  const start = prefix.length;
  const archive = Buffer.allocUnsafe(file.size - start);
  let written = 0;
  try {
    for (let offset = start; offset < file.size; ) {
      const data = await file.readUint8Array(offset, 1024 * 1024);
      if (!data.length) throw new Error();
      offset += data.length;
      const chunk = decipher.update(data);
      written += chunk.copy(archive, written);
    }
    written += decipher.final().copy(archive, written);
    if (written !== archive.length) throw new Error();
    return new Uint8ArrayReader(archive);
  } catch {
    throw new Error('密码不正确或项目文件已损坏。');
  }
}

async function parseEntry(entry: FileEntry) {
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const chunks: string[] = [];
  let bytes = 0;
  const sink = new WritableStream<Uint8Array>({
    write(chunk) {
      bytes += chunk.byteLength;
      if (bytes > entry.uncompressedSize) throw new Error(readError);
      chunks.push(decoder.decode(chunk, { stream: true }));
    },
  });
  await entry.getData(sink, { checkCrc32: true, checkOverlappingEntry: true });
  if (bytes !== entry.uncompressedSize) throw new Error(readError);
  chunks.push(decoder.decode());
  return JSON.parse(chunks.join('')) as unknown;
}

async function readArchive(source: InstanceType<typeof Uint8ArrayReader> | InstanceType<typeof FileZipReader>) {
  const reader = new ZipReader(source, zipOptions);
  try {
    let count = 0;
    let compressed = 0;
    let metadata: FileEntry | undefined;
    for await (const entry of reader.getEntriesGenerator()) {
      const { compressedSize, uncompressedSize } = entry;
      compressed += compressedSize;
      if (++count > maxEntries || !Number.isSafeInteger(compressedSize) || !Number.isSafeInteger(uncompressedSize)
        || compressedSize < 0 || uncompressedSize < 0 || compressed > source.size
        || excessiveExpansion(compressedSize, uncompressedSize)) throw new UnsafeArchive();
      if (!entry.directory && entry.filename === 'project.json') {
        if (metadata) throw new Error(readError);
        metadata = entry;
      }
    }
    if (!metadata) throw new Error(readError);
    return await parseEntry(metadata);
  } catch (error) {
    if (error instanceof UnsafeArchive) throw error;
    throw new Error(readError);
  } finally {
    await reader.close();
  }
}

async function readProjectData(path: string, password?: string): Promise<ProjectRead> {
  const file = await open(path, 'r');
  let protection: ProjectProtection | undefined;
  let value: unknown;
  try {
    const { size } = await file.stat();
    const source = new FileZipReader(file, size);
    const prefix = await source.readUint8Array(0, headerSize + tagSize);
    if (prefix.subarray(0, marker.length).equals(marker)) {
      if (size <= headerSize + tagSize) throw new Error('加密项目文件不完整。');
      if (prefix[marker.length] !== version) throw new Error('此项目的加密格式与当前应用不兼容。');
      if (password === undefined) return { locked: true };
      protection = await projectProtection(password, Buffer.from(prefix.subarray(saltStart, nonceStart)));
      value = await readArchive(await decrypt(source, prefix, protection));
    } else {
      value = await readArchive(source);
    }
  } finally {
    await file.close();
  }
  return { state: (await stateFormat).decodeProject(value), protection };
}

function utf8Stream(text: string) {
  const encoder = new TextEncoder();
  let offset = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      if (offset === text.length) {
        controller.close();
        return;
      }
      let end = Math.min(offset + 128 * 1024, text.length);
      const last = text.charCodeAt(end - 1);
      if (end < text.length && last >= 0xd800 && last <= 0xdbff) end++;
      controller.enqueue(encoder.encode(text.slice(offset, end)));
      offset = end;
    },
  });
}

async function writeArchive(file: FileHandle, json: string, protection: ProjectProtection | undefined, level: number) {
  const nonce = protection && randomBytes(nonceSize);
  const cipher = protection && nonce && createCipheriv('aes-256-gcm', protection.key, nonce, { authTagLength: tagSize });
  if (cipher && protection && nonce) {
    const header = Buffer.concat([marker, Buffer.from([version]), protection.salt, nonce]);
    cipher.setAAD(header);
    await file.writeFile(Buffer.concat([header, Buffer.alloc(tagSize)]));
  }
  const sink = new WritableStream<Uint8Array>({
    async write(chunk) { await file.writeFile(cipher ? cipher.update(chunk) : chunk); },
  });
  const zip = new ZipWriter(sink, zipOptions);
  const entry = await zip.add('project.json', utf8Stream(json), { level });
  await zip.close();
  if (cipher) {
    await file.writeFile(cipher.final());
    const tag = cipher.getAuthTag();
    const { bytesWritten } = await file.write(tag, 0, tag.length, headerSize);
    if (bytesWritten !== tag.length) throw new Error('无法写入完整的加密项目。');
  }
  return !excessiveExpansion(entry.compressedSize, entry.uncompressedSize);
}

async function writeProjectData(path: string, state: Workspace, protection?: ProjectProtection) {
  const json = JSON.stringify((await stateFormat).encodeProject(state));
  const staging = await mkdtemp(join(dirname(path), '.legal-redactor-'));
  const prepared = join(staging, 'project.lrproj');
  async function stage(level: number) {
    const file = await open(prepared, 'w', 0o600);
    try {
      if (!await writeArchive(file, json, protection, level)) return null;
      await file.sync();
      const { mtimeMs, size } = await file.stat();
      return { mtimeMs, size };
    } finally {
      await file.close();
    }
  }
  try {
    // Repetitive but legitimate text can exceed the reader's expansion guard. Store it uncompressed.
    const stamp = await stage(5) ?? await stage(0);
    if (!stamp) throw new Error('无法保存项目文件。');
    await replaceFile(prepared, path);
    return stamp;
  } finally {
    await rm(staging, { recursive: true, force: true }).catch(() => {});
  }
}

export = { projectProtection, readProjectData, writeProjectData };

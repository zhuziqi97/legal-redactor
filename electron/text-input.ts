const { open } = require('node:fs/promises') as typeof import('node:fs/promises');

const signatures = [
  '%PDF-', 'PK\x03\x04', 'PK\x05\x06', 'PK\x07\x08',
  '\x89PNG\r\n\x1a\n', '\xff\xd8\xff', 'GIF87a', 'GIF89a',
  '\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',
].map(signature => Buffer.from(signature, 'latin1'));

async function readTextInput(path: string, requested?: 'gb18030', preserveLineEndings = false) {
  const readError = '读取 TXT 文件失败。请检查文件仍可访问，再打开一次。';
  const file = await open(path, 'r').catch(() => { throw new Error(readError); });
  try {
    const { buffer: sample, bytesRead } = await file.read(Buffer.alloc(8192), 0, 8192, 0)
      .catch(() => { throw new Error(readError); });
    const bom = sample[0] === 0xff && sample[1] === 0xfe ? 'utf-16le'
      : sample[0] === 0xfe && sample[1] === 0xff ? 'utf-16be' : null;
    const utf8Bom = sample[0] === 0xef && sample[1] === 0xbb && sample[2] === 0xbf;
    if (signatures.some(signature => sample.subarray(0, signature.length).equals(signature))
      || (!bom && sample.subarray(0, bytesRead).includes(0))) {
      throw new Error('此文件不是纯文本。请将原文件另存为 TXT 后再打开。');
    }
    const encoding = requested ?? bom ?? 'utf-8';
    const decoder = new TextDecoder(encoding, { fatal: true });
    const chunks: string[] = [];
    let invalid = false;
    try {
      for await (const bytes of file.createReadStream({ start: 0, autoClose: false })) {
        try { chunks.push(decoder.decode(bytes, { stream: true })); }
        catch { invalid = true; break; }
      }
    } catch {
      throw new Error(readError);
    }
    if (!invalid) {
      try { chunks.push(decoder.decode()); }
      catch { invalid = true; }
    }
    if (invalid) {
      if (!requested && !bom && !utf8Bom) return { requiresEncoding: true as const };
      throw new Error(`TXT 解码失败（${encoding.toUpperCase()}）。请换用正确编码的文件。`);
    }
    const text = chunks.join('');
    if (!text.trim()) throw new Error('TXT 文件没有可识别的正文。');
    return { text: preserveLineEndings ? text : text.replace(/\r\n?/gu, '\n'), encoding };
  } finally {
    await file.close();
  }
}

export = { readTextInput };

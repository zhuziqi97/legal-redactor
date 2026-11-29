const { appendFile, stat } = require('node:fs/promises') as typeof import('node:fs/promises');
const { join } = require('node:path') as typeof import('node:path');
const { replaceFile } = require('./replace-file.cjs') as typeof import('./replace-file.js');

const maxLogBytes = 2 * 1024 * 1024;

function createDiagnostics(directory: string) {
  const active = join(directory, 'diagnostics.jsonl');
  const previous = join(directory, 'diagnostics.old.jsonl');
  let pending = Promise.resolve();

  function record(entry: Record<string, unknown>) {
    const line = JSON.stringify(entry) + '\n';
    const size = Buffer.byteLength(line);
    if (size > maxLogBytes) return;
    pending = pending.then(async () => {
      const current = await stat(active).catch((error: NodeJS.ErrnoException) => {
        if (error.code !== 'ENOENT') throw error;
      });
      if (current && current.size + size > maxLogBytes) await replaceFile(active, previous);
      await appendFile(active, line, 'utf8');
    }).catch(() => {});
  }

  return { record, flush: () => pending };
}

export = { createDiagnostics };

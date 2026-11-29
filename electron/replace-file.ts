const { rename } = require('node:fs/promises') as typeof import('node:fs/promises');
const { setTimeout: delay } = require('node:timers/promises') as typeof import('node:timers/promises');

const transientLocks = new Set(['EPERM', 'EACCES', 'EBUSY']);
const retryDelays = [15, 30, 60, 120];

async function replaceFile(source: string, target: string) {
  for (let attempt = 0; ; attempt++) {
    try {
      await rename(source, target);
      return;
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      const wait = retryDelays[attempt];
      if (process.platform !== 'win32' || !code || !transientLocks.has(code) || wait === undefined) throw error;
      await delay(wait);
    }
  }
}

export = { replaceFile };

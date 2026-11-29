const { parentPort, workerData } = require('node:worker_threads') as typeof import('node:worker_threads');
const { readWordFile } = require('./word-input.cjs') as typeof import('./word-input.js');

const port = parentPort!;
void readWordFile(workerData).then(
  text => port.postMessage({ text }),
  (error: Error) => port.postMessage({ error: error.message }),
);

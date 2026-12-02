type InferenceDevice = import('../engine/inference-devices.js').InferenceDevice;

type InferenceRequest = { id: number; op: 'discover' } | {
  id: number; op: 'prepare' | 'predict'; directory: string; device: InferenceDevice;
  cpuThreads?: number; texts?: string[]; labels?: string[]; macbert?: boolean;
};

type Session = {
  directory: string;
  device: string;
  cpuThreads: number;
  model: { release(): Promise<void>; predict(texts: string[], labels: string[]): Promise<unknown> };
};
let loaded: Session | undefined;

function explain(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

async function ensureSession(request: Exclude<InferenceRequest, {op: 'discover'}>, send: (message: object) => void) {
  const {directory, device} = request;
  const cpuThreads = device.backend === 'cpu' ? (request.cpuThreads ?? 0) : 0;
  const existing = loaded;
  if (existing?.directory === directory && existing.device === device.id && existing.cpuThreads === cpuThreads) {
    return {reusedSession: true, loadMs: 0};
  }
  send({phase: '正在加载模型'});
  const start = performance.now();
  loaded = undefined;
  await existing?.model.release();
  const engine = request.macbert
    ? (require('./macbert.cjs') as typeof import('./macbert.js')).NativeMacBert
    : (require('./otter.cjs') as typeof import('./otter.js')).NativeOtter;
  loaded = {directory, device: device.id, cpuThreads, model: await engine.load(directory, device, cpuThreads)};
  return {reusedSession: false, loadMs: performance.now() - start};
}

async function dispatch(request: InferenceRequest, send: (message: object) => void) {
  if (request.op === 'discover') return (require('./inference-environment.cjs') as typeof import('./inference-environment.js')).discoverInferenceEnvironment();
  const route = await ensureSession(request, send);
  if (request.op === 'prepare') return route;
  return loaded!.model.predict(request.texts!, request.labels!);
}

const parentPort = (process as NodeJS.Process & {parentPort: Electron.ParentPort}).parentPort;
let queue = Promise.resolve();
parentPort.on('message', (event: { data: InferenceRequest }) => {
  const request = event.data;
  const send = (message: object) => parentPort.postMessage({id: request.id, ...message});
  queue = queue.then(async () => {
    try {
      send({result: await dispatch(request, send)});
    } catch (error) {
      send({error: explain(error)});
    }
  });
});

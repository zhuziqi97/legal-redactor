import type { WorkspaceJob, WorkspaceWorkerMessage } from './contract.js';
const { rulePlan } = require('./rule-worker.cjs') as typeof import('./rule-worker.js');
type Prediction = import('../engine/model.js').Prediction;

type Job = WorkspaceJob & {id: number};
type Reply = {id: number; predictions?: Prediction[][]; inferenceError?: string};

const port = (process as NodeJS.Process & {parentPort: Electron.ParentPort}).parentPort;
const cache = new Map<string, {provider: string; batches: Map<string, Prediction[][]>}>();
const modules = Promise.all([(import('./engine/workspace.js' as string) as Promise<typeof import('../engine/workspace.js')>), (import('./engine/model.js' as string) as Promise<typeof import('../engine/model.js')>)]);
let prediction: {id: number; resolve: (result: Prediction[][]) => void; reject: (error: Error) => void} | undefined;

async function dispatch(job: Job) {
  const [{runWorkspace, materialView, analyzeMaterial}, {scanCandidates}] = await modules;
  if ('material' in job) return {current: materialView(job.material)};
  const {id, state, request, provider, rulesOnly, ruleExecutable} = job;
  if (request.op !== 'scan' && request.op !== 'reviseMaterial') return runWorkspace(state, request);
  const send = (message: WorkspaceWorkerMessage) => port.postMessage(message);
  const phase = (text: string) => send({id, phase: text});
  const live = new Set(state.materials.map(doc => doc.id));
  for (const material of cache.keys()) if (!live.has(material)) cache.delete(material);
  const prior = cache.get(request.materialId);
  const current = new Map<string, Prediction[][]>();
  let evaluated = 0;
  let reused = 0;
  let modelMs = 0;
  const started = performance.now();

  async function predict(texts: string[], labels: string[]) {
    const key = JSON.stringify([labels, texts]);
    const previous = current.get(key) ?? (prior?.provider === provider ? prior.batches.get(key) : undefined);
    if (previous) {
      reused += texts.length;
      current.set(key, previous);
      return previous;
    }
    const before = performance.now();
    evaluated += texts.length;
    const result = await new Promise<Prediction[][]>((resolve, reject) => {
      prediction = {id, resolve, reject};
      send({id, inference: {texts, labels}});
    });
    modelMs += performance.now() - before;
    current.set(key, result);
    return result;
  }

  phase('正在分析');
  const planner = ruleExecutable ? rulePlan(ruleExecutable, async (texts, labels) => {
    phase('正在分析原文');
    return predict(texts, labels);
  }) : undefined;
  await analyzeMaterial(state, request, rulesOnly || planner ? undefined : async (text, free, known) => {
    const hits = await scanCandidates(text, free, known, predict, (done, total) => {
      phase(`已分析 ${done} / ${total} 段`);
    });
    phase('正在更新映射');
    return hits;
  }, undefined, planner);
  cache.set(request.materialId, {provider, batches: current});
  send({id, diagnostic: {stage: 'analysis', revision: request.revision, native: !rulesOnly, preferredEP: rulesOnly ? '' : provider,
    reused, evaluated, modelMs, totalMs: performance.now() - started}});
  return {state};
}

port.on('message', ({data}: {data: Job | Reply}) => {
  if ('request' in data || 'material' in data) {
    void dispatch(data).then(
      result => port.postMessage({id: data.id, result} satisfies WorkspaceWorkerMessage),
      error => port.postMessage({id: data.id, error: error instanceof Error ? error.message : String(error)} satisfies WorkspaceWorkerMessage),
    );
  } else if (prediction?.id === data.id) {
    const waiter = prediction;
    prediction = undefined;
    if (data.inferenceError) waiter.reject(new Error(data.inferenceError));
    else waiter.resolve(data.predictions!);
  }
});

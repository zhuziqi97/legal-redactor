import type { EngineReply, EngineRequest, WorkspaceJob, WorkspaceResult, WorkspaceWorkerMessage } from './contract.js';
import type { Session, WindowSession } from './session-types.js';
import type { InferenceDevice, InferenceStatus } from '../engine/inference-devices.js';
import type { Preferences } from '../engine/preferences.js';
import type { Request } from '../engine/workspace-types.js';
import type { Prediction } from '../engine/model.js';
const { utilityProcess } = require('electron') as typeof import('electron');
const { existsSync } = require('node:fs') as typeof import('node:fs');
const { availableParallelism } = require('node:os') as typeof import('node:os');
const { join } = require('node:path') as typeof import('node:path');
const { inferenceBackends } = require('./engine/preferences.js') as typeof import('../engine/preferences.js');
const { backendLabels, cpuDevice, cpuThreadCount, deviceOption, gpuBackendOptions, previousDeviceLabel,
  resolveCpuThreads, selectDevice } =
  require('./engine/inference-devices.js') as typeof import('../engine/inference-devices.js');
const { projectChanged, serialize } = require('./workspace-session.cjs') as typeof import('./workspace-session.js');

type AnalysisDependencies = {
  nativeModel?: string;
  ruleExecutable?: string;
  rulesOnly: boolean;
  preference: () => Preferences['inference'];
  diagnose: (record: Record<string, unknown>) => void;
  statusChanged: (status: InferenceStatus) => void;
  idleReleaseMs: number;
  inferenceTimeouts: { prepareMs: number; firstPredictMs: number; predictMs: number };
};

function createAnalysis({nativeModel, ruleExecutable, rulesOnly, preference, diagnose, statusChanged, idleReleaseMs,
  inferenceTimeouts}: AnalysisDependencies) {
  const qwen = !!nativeModel && existsSync(join(nativeModel, 'model.json'));
  const nativeEnabled = !!nativeModel && (qwen
    ? !!ruleExecutable && existsSync(ruleExecutable) && existsSync(join(nativeModel, 'cpu_int8_folded.onnx'))
    : existsSync(join(nativeModel, 'otter.onnx')));

  type InferenceRoute = {reusedSession: boolean; loadMs: number};
  type InferencePending = {
    resolve: (value: unknown) => void;
    reject: (error: Error) => void;
    progress?: (phase: string) => void;
    owner?: Session;
    message: object;
    op: 'discover' | 'prepare' | 'predict';
    device?: InferenceDevice;
    timeoutMs?: number;
  };

  class InferenceError extends Error {}

  let detectedDevices: InferenceDevice[] = [];
  let environmentReady = Promise.resolve();
  let environmentDetected = false;
  let autoUsesCpu = false;
  let activeDevice = '';

  function selectedDevice(choice = preference().provider) {
    return choice === 'auto' && autoUsesCpu ? cpuDevice : selectDevice(detectedDevices, choice);
  }

  function inferenceStatus(): InferenceStatus {
    const options = [{id: 'auto', label: '自动'}, deviceOption(cpuDevice), ...detectedDevices.map(deviceOption)];
    const gpuBackends = gpuBackendOptions(detectedDevices);
    const maxThreads = Math.max(1, availableParallelism());
    const cpuThreads = { default: cpuThreadCount(maxThreads), max: maxThreads };
    const {provider, label} = preference();
    const selected = selectedDevice();
    if (!selected) {
      const suffix = environmentDetected ? '（不可用）' : '';
      options.push({id: provider, label: previousDeviceLabel(provider, label) + suffix});
      if (provider !== 'auto' && provider !== 'cpu') {
        const backend = provider.split(':', 1)[0];
        const backendName = Object.hasOwn(backendLabels, backend)
          ? backendLabels[backend as keyof typeof backendLabels] : backend;
        const cardName = label ? label.replace(/\s*·\s*[^·]+$/u, '') : '上次选择的显卡';
        const existing = gpuBackends.find(entry => entry.id === backend);
        if (existing) {
          if (provider !== backend && !existing.cards.some(card => card.id === provider)) {
            existing.cards.push({ id: provider, label: cardName + suffix });
          }
        } else {
          gpuBackends.push({
            id: backend,
            label: backendName + suffix,
            cards: provider !== backend ? [{ id: provider, label: cardName + suffix }] : [],
          });
        }
      }
    }
    return {options, gpuBackends, cpuThreads, selected: environmentDetected ? selected?.name ?? '' : '', active: activeDevice};
  }

  function publishInferenceStatus() {
    statusChanged(inferenceStatus());
  }

  async function probeEnvironment() {
    const started = performance.now();
    const allowed = new Set(inferenceBackends(process.platform, process.arch));
    try {
      const { devices, backends } = await infer('discover') as {devices: InferenceDevice[]; backends: string[]};
      detectedDevices = devices.filter(device => allowed.has(device.backend) && (!qwen || device.backend === 'dml'));
      if (qwen) {
        const eligible = (device: InferenceDevice) => device.automatic !== false && (device.memoryMiB ?? 0) >= 5632;
        detectedDevices = detectedDevices.map(device => ({...device, automatic: eligible(device)}));
      }
      diagnose({stage: 'inference-environment', backends, options: detectedDevices.map(device => device.backend),
        elapsedMs: performance.now() - started});
    } catch (error) {
      diagnose({stage: 'inference-environment', error: String(error), elapsedMs: performance.now() - started});
    }
    environmentDetected = true;
    publishInferenceStatus();
  }

  const inferencePending = new Map<number, InferencePending>();
  let nativeWorker: ReturnType<typeof utilityProcess.fork> | undefined;
  let inferenceId = 0;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;
  let activeTimer: ReturnType<typeof setTimeout> | undefined;
  let activeTimeoutId: number | undefined;

  function clearWatchdog() {
    clearTimeout(activeTimer);
    activeTimer = undefined;
    activeTimeoutId = undefined;
  }

  // Only time the head-of-queue request so queued windows never falsely time out while waiting.
  function syncWatchdog() {
    const head = inferencePending.entries().next().value as [number, InferencePending] | undefined;
    if (!head || !head[1].timeoutMs) {
      clearWatchdog();
      return;
    }
    const [id, waiter] = head;
    if (activeTimeoutId === id) return;
    clearWatchdog();
    activeTimeoutId = id;
    activeTimer = setTimeout(() => timeoutInference(id, waiter), waiter.timeoutMs);
  }

  function timeoutInference(id: number, waiter: InferencePending) {
    clearWatchdog();
    const child = nativeWorker;
    if (!child || inferencePending.get(id) !== waiter) return;
    diagnose({stage: 'inference-timeout', op: waiter.op, provider: waiter.device?.backend,
      device: waiter.device?.name, timeoutMs: waiter.timeoutMs});
    nativeWorker = undefined;
    child.kill();
    inferencePending.delete(id);
    waiter.reject(new InferenceError('推理设备响应超时。'));
    for (const remaining of inferencePending.values()) inferenceWorker().postMessage(remaining.message);
    syncWatchdog();
    scheduleRelease();
  }

  function inferenceWorker() {
    if (nativeWorker) return nativeWorker;
    const child = utilityProcess.fork(join(__dirname, 'inference-worker.cjs'), [], { serviceName: 'Otter ONNX Runtime' });
    child.on('message', (message: { id: number; result?: unknown; error?: string; phase?: string }) => {
      const waiter = inferencePending.get(message.id);
      if (!waiter || nativeWorker !== child) return;
      if (message.phase !== undefined) {
        waiter.progress?.(message.phase);
        return;
      }
      inferencePending.delete(message.id);
      syncWatchdog();
      if (message.error) waiter.reject(new InferenceError(message.error));
      else waiter.resolve(message.result);
      scheduleRelease();
    });
    child.on('exit', () => {
      if (nativeWorker !== child) return;
      nativeWorker = undefined;
      clearWatchdog();
      for (const waiter of inferencePending.values()) waiter.reject(new InferenceError('ONNX Runtime 进程已经退出。'));
      inferencePending.clear();
    });
    nativeWorker = child;
    return child;
  }

  function infer(op: 'discover' | 'prepare' | 'predict', device?: InferenceDevice, input?: { texts: string[]; labels: string[] },
    progress?: (phase: string) => void, owner?: Session, timeoutMs?: number, cpuThreads = 0) {
    clearTimeout(idleTimer);
    const id = ++inferenceId;
    const message = op === 'discover' ? { id, op } : { id, op, directory: nativeModel, device, cpuThreads, qwen, ...input };
    return new Promise((resolve, reject) => {
      inferencePending.set(id, { resolve, reject, progress, owner, message, op, device, timeoutMs });
      inferenceWorker().postMessage(message);
      syncWatchdog();
    });
  }

  function scheduleRelease() {
    clearTimeout(idleTimer);
    if (nativeWorker && !inferencePending.size) idleTimer = setTimeout(releaseInference, idleReleaseMs);
  }

  // Ending the process returns the model session, its GPU memory and any loaded runtime to the system.
  function releaseInference() {
    clearTimeout(idleTimer);
    const child = nativeWorker;
    if (!child || inferencePending.size) return;
    clearWatchdog();
    nativeWorker = undefined;
    child.kill();
  }

  // A native run cannot be interrupted, so cancelling restarts the process and resubmits other windows' requests.
  function abandonInference(owner: Session) {
    const child = nativeWorker;
    const abandoned = [...inferencePending].filter(([, waiter]) => waiter.owner === owner);
    if (!child || !abandoned.length) return;
    clearWatchdog();
    nativeWorker = undefined;
    child.kill();
    for (const [id, waiter] of abandoned) {
      inferencePending.delete(id);
      waiter.reject(new InferenceError('已取消识别。'));
    }
    for (const waiter of inferencePending.values()) inferenceWorker().postMessage(waiter.message);
    syncWatchdog();
    scheduleRelease();
  }

  function finishWorker(session: Session, child: ReturnType<typeof utilityProcess.fork>, message: string) {
    if (session.worker !== child) return;
    session.worker = undefined;
    const request = session.pending;
    session.pending = undefined;
    request?.reject(new Error(message));
  }

  function startWorker(session: Session) {
    const child = utilityProcess.fork(join(__dirname, 'workspace-worker.cjs'), [], { serviceName: '脱敏引擎' });
    session.worker = child;
    child.on('message', (message: WorkspaceWorkerMessage) => {
      const pending = session.pending;
      if (session.worker !== child || !pending || message.id !== pending.id) return;
      if ('inference' in message) {
        const reply = (value: object) => {
          if (session.worker === child && session.pending === pending) child.postMessage({id: pending.id, ...value});
        };
        const timeoutMs = pending.watchdog
          ? (pending.watchdog.cold ? pending.watchdog.coldMs : pending.watchdog.warmMs) : undefined;
        infer('predict', pending.device, message.inference, pending.progress, session, timeoutMs, pending.cpuThreads ?? 0).then(result => {
          if (pending.watchdog) pending.watchdog.cold = false;
          if (session.worker === child && session.pending === pending &&
              selectedDevice()?.id === pending.device.id && activeDevice !== pending.device.name) {
            activeDevice = pending.device.name;
            publishInferenceStatus();
          }
          reply({predictions: result as Prediction[][]});
        }, error => {
          pending.inferenceError = error;
          reply({inferenceError: error.message});
        });

        return;
      }
      if ('diagnostic' in message) {
        diagnose({...message.diagnostic, elapsedMs: performance.now() - pending.started});
        return;
      }
      if ('phase' in message) {
        pending.progress(message.phase);
        return;
      }
      session.pending = undefined;
      if ('error' in message) pending.reject(pending.inferenceError ?? new Error(message.error));
      else pending.resolve(message.result);
    });
    child.on('exit', () => finishWorker(session, child, '本地脱敏引擎已退出，请重试。'));
    return child;
  }

  function requestWorkspace(session: Session, job: WorkspaceJob, progress: (phase: string) => void, device = cpuDevice,
    watchdog?: { coldMs: number; warmMs: number; cold: boolean }, cpuThreads = 0) {
    if (session.pending) throw new Error('请等待当前操作完成。');
    const id = ++session.nextId;
    const child = session.worker ?? startWorker(session);
    return new Promise<WorkspaceResult>((resolve, reject) => {
      session.pending = {id, resolve, reject, progress, device, cpuThreads, watchdog, started: performance.now()};
      child.postMessage({id, ...job});
    });
  }

  async function runEngine<R extends Exclude<EngineRequest, {op: 'findOriginal' | 'scan' | 'reviseMaterial'}>>(session: Session,
    request: R, progress: (phase: string) => void): Promise<EngineReply<R>> {
    let job: WorkspaceJob;
    if (request.op === 'open') {
      const material = session.state.materials.find(doc => doc.id === request.materialId);
      if (!material) throw new Error('找不到这份材料。');
      job = {material};
    } else {
      job = {state: session.state, request, provider: cpuDevice.id, rulesOnly};
    }
    const result = await requestWorkspace(session, job, progress);
    if (request.op === 'open') session.state = {...session.state, activeId: request.materialId};
    if (typeof result === 'object' && 'state' in result) {
      const {state, ...payload} = result;
      if (state) session.state = state;
      return payload as EngineReply<R>;
    }
    return result as EngineReply<R>;
  }

  function stopWorker(session: Session) {
    const child = session.worker;
    if (!child) return;
    finishWorker(session, child, '已取消识别。');
    child.kill();
  }

  function cancelAnalysis(session: Session) {
    if (!session.scan) return;
    session.scan.cancelled = true;
    if (!session.analysis) return;
    stopWorker(session.analysis);
    abandonInference(session.analysis);
  }

  async function analyze(session: WindowSession, input: Extract<Request, {op: 'scan' | 'reviseMaterial'}> & {queueMs?: number},
    progress: (phase: string) => void) {
    if (session.scan) throw new Error('当前工作区已有分析任务。');
    if (!nativeEnabled && !rulesOnly) throw new Error('找不到本地 ONNX 模型，请检查发行包资源或开发环境的 REDACTOR_ONNX_DIR。');
    const job = { materialId: input.materialId, cancelled: false };
    const preferredEP = preference().provider;
    const started = performance.now();
    session.scan = job;
    const analysis = session.analysis ??= { state: session.state, nextId: 0 };
    const assertCurrent = () => {
      if (job.cancelled) throw new Error('已取消识别。');
      const doc = session.state.materials.find(row => row.id === input.materialId);
      if (!doc || (doc.revision ?? 1) !== input.revision) throw new Error('材料已更新，请分析最新修订。');
    };
    let firstFeedbackMs: number | undefined;
    const phase = (message: string) => {
      if (job.cancelled) return;
      firstFeedbackMs ??= performance.now() - started;
      progress(message);
    };
    async function recognize(device: InferenceDevice, usedFallback: boolean) {
      const autoGpu = preferredEP === 'auto' && device.backend !== 'cpu';
      const requestedThreads = preferredEP === 'cpu' && device.backend === 'cpu' ? preference().cpuThreads : 0;
      const route = rulesOnly ? undefined : await infer('prepare', device, undefined, phase, analysis,
        autoGpu ? inferenceTimeouts.prepareMs : undefined, requestedThreads) as InferenceRoute;
      assertCurrent();
      const watchdog = autoGpu
        ? { coldMs: inferenceTimeouts.firstPredictMs, warmMs: inferenceTimeouts.predictMs, cold: !route?.reusedSession }
        : undefined;
      for (;;) {
        const {base, analysisRevision} = await serialize(session, () => {
          assertCurrent();
          return {base: session.state, analysisRevision: session.analysisRevision};
        });
        const prepared = await requestWorkspace(analysis, {state: base, request: input, provider: device.id, rulesOnly,
          ruleExecutable: qwen && !rulesOnly ? ruleExecutable : undefined},
          phase, device, watchdog, requestedThreads);
        if (typeof prepared !== 'object' || !('state' in prepared) || !prepared.state) throw new Error('未收到材料识别结果。');
        const next = prepared.state;
        const changed = next.revision !== base.revision;
        const result = await serialize(session, async () => {
          assertCurrent();
          if (session.analysisRevision !== analysisRevision) return null;
          const latest = new Map(session.state.materials.map(doc => [doc.id, doc]));
          for (const doc of next.materials) {
            const current = latest.get(doc.id)!;
            doc.title = current.title;
            if (current.exported === undefined) delete doc.exported;
            else doc.exported = current.exported;
          }
          next.activeId = session.state.activeId;
          next.revision = session.state.revision + Number(changed);
          analysis.state = next;
          const previewStart = performance.now();
          const view = await runEngine(analysis, { op: 'view' }, phase);
          assertCurrent();
          session.state = next;
          if (changed) {
            session.analysisRevision++;
            projectChanged(session);
          }
          diagnose({stage: 'analysis-view', preferredEP, provider: route && device.backend,
            device: route && device.name, deviceIndex: route && device.index,
            cpuThreads: route && device.backend === 'cpu' ? resolveCpuThreads(requestedThreads, availableParallelism()) : undefined,
            usedFallback, reusedSession: route?.reusedSession, modelLoadMs: route?.loadMs, queueMs: input.queueMs ?? 0,
            firstFeedbackMs, previewMs: performance.now() - previewStart, elapsedMs: performance.now() - started});
          return view;
        });
        if (result) return result;
        phase('工作区已有更新，正在重新整理映射');
      }
    }
    try {
      await environmentReady;
      assertCurrent();
      let device = rulesOnly ? cpuDevice : selectedDevice(preferredEP);
      if (!device) throw new Error('所选推理设备不可用。请在设置中重新选择。');
      let usedFallback = false;
      for (;;) {
        try { return await recognize(device, usedFallback); }
        catch (failure) {
          assertCurrent();
          if (!(failure instanceof InferenceError)) throw failure;
          diagnose({stage: 'inference-error', preferredEP, provider: device.backend, message: failure.message});
          if (preferredEP === 'auto' && device.backend !== 'cpu') {
            autoUsesCpu = true;
            if (preference().provider === 'auto') activeDevice = '';
            publishInferenceStatus();
            device = cpuDevice;
            usedFallback = true;
            continue;
          }
          if (selectedDevice()?.id === device.id) {
            activeDevice = '';
            publishInferenceStatus();
          }
          throw new Error(preferredEP === 'auto' ? '识别失败，请重试。' : '所选设备无法完成识别。请在设置中重新选择或重试。');
        }
      }
    } finally {
      if (session.scan === job) session.scan = undefined;
      analysis.state = session.state;
    }
  }

  function detectEnvironment() {
    environmentReady = probeEnvironment();
    return environmentReady;
  }

  function deviceChanged() {
    activeDevice = '';
    publishInferenceStatus();
    releaseInference();
  }

  return { analyze, cancelAnalysis, runEngine, stopWorker, inferenceStatus, selectedDevice, deviceChanged, detectEnvironment, releaseInference };
}

export = { createAnalysis };

export const backendLabels = {
  cpu: 'CPU', dml: 'DirectML', webgpu: 'WebGPU', cuda: 'CUDA', tensorrt: 'TensorRT', coreml: 'CoreML',
} as const;

export type Backend = keyof typeof backendLabels;
export type InferenceDevice = {
  id: string;
  backend: Backend;
  name: string;
  index?: number;
  /** Dedicated GPU memory in MiB when known. */
  memoryMiB?: number;
  /** False keeps a device out of the automatic choice while it remains selectable. */
  automatic?: boolean;
};
export type InferenceOption = { id: string; label: string };
export type GpuCardOption = { id: string; label: string };
export type GpuBackendOption = {
  id: string;
  label: string;
  cards: GpuCardOption[];
};
export type CpuThreadConfig = { default: number; max: number };
export type InferenceStatus = {
  options: InferenceOption[];
  gpuBackends: GpuBackendOption[];
  cpuThreads: CpuThreadConfig;
  selected: string;
  active: string;
};

export const cpuDevice: InferenceDevice = { id: 'cpu', backend: 'cpu', name: 'CPU' };
export const automaticGpu = 'GPU（自动选择）';

// Cap at 8 threads to fit within P-cores / one CCD and avoid E-core barrier stalls on hybrid CPUs.
export function cpuThreadCount(parallelism: number) {
  const cores = Math.max(1, Math.floor(parallelism));
  return Math.min(cores, Math.max(4, Math.min(8, Math.floor(cores / 2))));
}

export function resolveCpuThreads(requested = 0, parallelism = 4) {
  const max = Math.max(1, Math.floor(parallelism));
  if (Number.isSafeInteger(requested) && requested > 0) return Math.min(max, requested);
  return cpuThreadCount(max);
}

export function gpuBackendOptions(devices: InferenceDevice[]): GpuBackendOption[] {
  const order: Exclude<Backend, 'cpu'>[] = [];
  const grouped = new Map<Exclude<Backend, 'cpu'>, InferenceDevice[]>();
  for (const device of devices) {
    if (device.backend === 'cpu') continue;
    if (!grouped.has(device.backend)) {
      order.push(device.backend);
      grouped.set(device.backend, []);
    }
    grouped.get(device.backend)!.push(device);
  }
  return order.map(backend => {
    const list = grouped.get(backend)!;
    const named = list.filter(device => device.index !== undefined);
    const cards: GpuCardOption[] = named.length
      ? [
        ...named.map(device => ({ id: device.id, label: device.name })),
        ...(list.some(device => device.id === backend) ? [{ id: backend, label: '自动选择' }] : []),
      ]
      : [];
    return { id: backend, label: backendLabels[backend], cards };
  });
}

export function deviceOption(device: InferenceDevice): InferenceOption {
  return { id: device.id, label: device.backend === 'cpu' ? 'CPU' : `${device.name} · ${backendLabels[device.backend]}` };
}

export function selectDevice(devices: InferenceDevice[], choice: string) {
  if (choice === 'auto') return devices.find(device => device.automatic !== false) ?? cpuDevice;
  if (choice === 'cpu') return cpuDevice;
  return devices.find(device => device.id === choice);
}

export function previousDeviceLabel(choice: string, label: string) {
  if (label) return label;
  const backend = choice.split(':', 1)[0] as Backend;
  if (backend === 'coreml') return 'Apple 芯片 · CoreML';
  return Object.hasOwn(backendLabels, backend) ? `${automaticGpu} · ${backendLabels[backend]}` : '上次选择的设备';
}

const ort = require('onnxruntime-node') as typeof import('onnxruntime-node');
const { Tokenizer } = require('tokenizers') as typeof import('tokenizers');
const { readFileSync } = require('node:fs') as typeof import('node:fs');
const { availableParallelism } = require('node:os') as typeof import('node:os');
const { join } = require('node:path') as typeof import('node:path');
const { resolveCpuThreads } =
  require('./engine/inference-devices.js') as typeof import('../engine/inference-devices.js');

type Device = import('../engine/inference-devices.js').InferenceDevice;
type Prediction = import('../engine/model.js').Prediction;
type Session = import('onnxruntime-node').InferenceSession;
type Encoding = {ids: number[]; offsets: [number, number][]; chars: number};
type Crf = {
  class_bias: number[]; start_transitions: number[]; end_transitions: number[]; transitions: number[][];
};
const kinds = ['person', 'organization', 'location'];
const states = 14;
const options = {addSpecialTokens: false};

function decode(data: Float32Array, offset: number, length: number, crf: Crf): Prediction[] {
  if (!length) return [];
  const emission = (pos: number, tag: number) =>
    Math.fround(data[offset + pos * states + tag] + (tag < 2 ? 0 : crf.class_bias[(tag - 2) >> 2]));
  let scores = crf.start_transitions.map((score, tag) => Math.fround(score + emission(0, tag)));
  const predecessors = new Uint8Array(length * states);
  for (let pos = 1; pos < length; pos++) {
    const next = [];
    for (let tag = 0; tag < states; tag++) {
      let best = -Infinity;
      let parent = 0;
      for (let prior = 0; prior < states; prior++) {
        const score = Math.fround(scores[prior] + crf.transitions[prior][tag]);
        if (score > best) [best, parent] = [score, prior];
      }
      predecessors[pos * states + tag] = parent;
      next.push(Math.fround(best + emission(pos, tag)));
    }
    scores = next;
  }
  scores = scores.map((score, tag) => Math.fround(score + crf.end_transitions[tag]));
  const tags = new Uint8Array(length);
  tags[length - 1] = scores.indexOf(Math.max(...scores));
  for (let pos = length - 1; pos > 0; pos--) tags[pos - 1] = predecessors[pos * states + tags[pos]];
  const spans: Prediction[] = [];
  for (let start = 0; start < length;) {
    const tag = tags[start];
    let end = start + 1;
    if (tag === 1) {
      while (end < length && tags[end] === 1) end++;
      spans.push({start, end, label: 'keep'});
    } else if (tag >= 2) {
      const kind = kinds[(tag - 2) >> 2];
      if ((tag - 2) % 4 === 0) {
        while (end < length && tags[end] === tag + 1) end++;
        if (end < length && tags[end] === tag + 2) end++;
        spans.push({start, end, label: kind});
      } else if ((tag - 2) % 4 === 3) spans.push({start, end, label: kind});
    }
    start = end;
  }
  return spans;
}

class NativeMacBert {
  private readonly tokenizer;
  private readonly pad: number;
  private readonly crf: Crf;
  private readonly tokenLimit: number;

  constructor(directory: string, private readonly session: Session) {
    this.tokenizer = Tokenizer.fromFile(join(directory, 'tokenizer', 'tokenizer.json'));
    this.tokenizer.disablePadding();
    this.tokenizer.disableTruncation();
    this.pad = this.tokenizer.tokenToId('[PAD]') ?? 0;
    this.crf = JSON.parse(readFileSync(join(directory, 'crf_params.json'), 'utf8'));
    this.tokenLimit = JSON.parse(readFileSync(join(directory, 'encoder_config.json'), 'utf8')).max_position_embeddings;
    this.crf.class_bias = this.crf.class_bias.map(Math.fround);
    this.crf.start_transitions = this.crf.start_transitions.map(Math.fround);
    this.crf.end_transitions = this.crf.end_transitions.map(Math.fround);
    this.crf.transitions = this.crf.transitions.map(row => row.map(Math.fround));
  }

  static async load(directory: string, device: Device, cpuThreads = 0) {
    const {backend, index} = device;
    if (backend !== 'cpu' && backend !== 'dml') throw new Error('MacBERT supports only CPU and DirectML.');
    const cpu = backend === 'cpu';
    const graph = cpu ? 'cpu_fp32_folded.onnx' : 'gpu_fp16.onnx';
    const session = await ort.InferenceSession.create(join(directory, graph), {
      executionProviders: [index === undefined ? backend : {name: backend, deviceId: index}],
      intraOpNumThreads: cpu ? resolveCpuThreads(cpuThreads, availableParallelism()) : 4,
      interOpNumThreads: 1, executionMode: 'sequential', enableMemPattern: cpu, logSeverityLevel: 3,
    });
    try {
      return new NativeMacBert(directory, session);
    } catch (error) {
      await session.release();
      throw error;
    }
  }

  release() {
    return this.session.release();
  }

  private async encode(text: string): Promise<Encoding> {
    const row = await this.tokenizer.encode(text, null, options);
    const offsets: [number, number][] = row.getOffsets().map(([start, end]) => [start, end]);
    return {ids: row.getIds(), offsets, chars: [...text].length};
  }

  async predict(texts: string[]): Promise<Prediction[][]> {
    if (!texts.length) return [];
    return this.run(await Promise.all(texts.map(text => this.encode(text))));
  }

  private async run(batch: Encoding[]) {
    const tokens = Math.max(...batch.map(row => row.ids.length));
    if (!tokens) return batch.map(() => []);
    if (tokens > this.tokenLimit) throw new Error('MacBERT input exceeds the position embedding limit.');
    const chars = Math.max(1, ...batch.map(row => row.chars));
    const ids = new BigInt64Array(batch.length * tokens).fill(BigInt(this.pad));
    const attention = new BigInt64Array(ids.length);
    const aligned = new BigInt64Array(batch.length * chars);
    const left = new BigInt64Array(aligned.length);
    const right = new BigInt64Array(aligned.length);
    for (const [index, row] of batch.entries()) {
      ids.set(BigInt64Array.from(row.ids, BigInt), index * tokens);
      attention.fill(1n, index * tokens, index * tokens + row.ids.length);
      const base = index * chars;
      const covered = new Uint8Array(row.chars);
      for (const [token, [a, stop]] of row.offsets.entries()) {
        const b = Math.min(row.chars, stop);
        for (let at = a; at < b; at++) {
          covered[at] = 1;
          aligned[base + at] = BigInt(token);
          left[base + at] = BigInt(Math.min(at - a, 15));
          right[base + at] = BigInt(Math.min(b - 1 - at, 15));
        }
      }
      for (let at = 1; at < row.chars; at++) if (!covered[at]) aligned[base + at] = aligned[base + at - 1];
    }
    const tensor = (data: BigInt64Array, width: number) => new ort.Tensor('int64', data, [batch.length, width]);
    const {emissions} = await this.session.run({
      input_ids: tensor(ids, tokens), attention_mask: tensor(attention, tokens),
      char_to_token: tensor(aligned, chars), char_left_off: tensor(left, chars), char_right_off: tensor(right, chars),
    });
    if (!(emissions?.data instanceof Float32Array) || emissions.dims.join() !== [batch.length, chars, states].join()) {
      throw new Error('MacBERT 输出形状不匹配。');
    }
    const data = emissions.data;
    return batch.map((row, index) => decode(data, index * chars * states, row.chars, this.crf));
  }

}

export = {NativeMacBert};

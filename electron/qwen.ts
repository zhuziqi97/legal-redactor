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

function loadRemapping(path: string) {
  const file = readFileSync(path);
  const offset = 10 + file.readUInt16LE(8);
  const header = file.toString('ascii', 10, offset);
  const size = Number(/'shape':\s*\((\d+),\)/u.exec(header)?.[1]);
  if (!file.subarray(0, 8).equals(Buffer.from([0x93, 78, 85, 77, 80, 89, 1, 0])) ||
      !header.includes("'descr': '<i4'") || !header.includes("'fortran_order': False") ||
      size <= 0 || offset + size * 4 !== file.length) throw new Error('Qwen 词表映射格式不匹配。');
  return Int32Array.from({length: size}, (_, index) => file.readInt32LE(offset + index * 4));
}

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

class NativeQwen {
  private readonly tokenizer;
  private readonly remapping: Int32Array;
  private readonly pad: number;
  private readonly crf: Crf;
  private readonly sessions = new Map<number, Session>();
  private readonly encodedCharacters = new Map<string, Promise<number[]>>();

  constructor(private readonly directory: string, private readonly device: Device, private readonly cpuThreads: number) {
    if (device.backend !== 'cpu' && device.backend !== 'dml') throw new Error('该设备暂不支持此识别模型。');
    this.tokenizer = Tokenizer.fromFile(join(directory, 'tokenizer.json'));
    this.remapping = loadRemapping(join(directory, 'old_to_new.npy'));
    this.pad = this.remapping[this.tokenizer.tokenToId('<|endoftext|>') ?? 0];
    this.crf = JSON.parse(readFileSync(join(directory, 'crf_params.json'), 'utf8'));
    this.crf.class_bias = this.crf.class_bias.map(Math.fround);
    this.crf.start_transitions = this.crf.start_transitions.map(Math.fround);
    this.crf.end_transitions = this.crf.end_transitions.map(Math.fround);
    this.crf.transitions = this.crf.transitions.map(row => row.map(Math.fround));
  }

  static async load(directory: string, device: Device, cpuThreads = 0) {
    const model = new NativeQwen(directory, device, cpuThreads);
    await model.session(device.backend === 'cpu' ? 0 : 64);
    return model;
  }

  private async session(bucket: number) {
    const cached = this.sessions.get(bucket);
    if (cached) return cached;
    const {backend, index} = this.device;
    const cpu = backend === 'cpu';
    const session = await ort.InferenceSession.create(
      join(this.directory, cpu ? 'cpu_int8_folded.onnx' : `gpu_t${bucket}.onnx`), {
        executionProviders: [index === undefined ? backend : {name: backend, deviceId: index}],
        intraOpNumThreads: cpu ? resolveCpuThreads(this.cpuThreads, availableParallelism()) : 4,
        interOpNumThreads: 1, executionMode: 'sequential', enableMemPattern: cpu, logSeverityLevel: 3,
      });
    this.sessions.set(bucket, session);
    return session;
  }

  async release() {
    await Promise.all([...this.sessions.values()].map(session => session.release()));
    this.sessions.clear();
  }

  private encodeCharacter(char: string) {
    const prior = this.encodedCharacters.get(char);
    if (prior) return prior;
    const encoded = this.tokenizer.encode(char, null, options).then(async tokens => {
      const ids: number[] = [];
      for (const token of tokens.getIds()) {
        const mapped = this.remapping[token];
        if (mapped >= 0) ids.push(mapped);
        else for (const byte of Buffer.from(char)) {
          const fallback = await this.tokenizer.encode(String.fromCharCode(byte), null, options);
          ids.push(...fallback.getIds().map(id => Math.max(0, this.remapping[id])));
        }
      }
      return ids;
    });
    if (this.encodedCharacters.size >= 2048) this.encodedCharacters.clear();
    this.encodedCharacters.set(char, encoded);
    return encoded;
  }

  private async encode(text: string): Promise<Encoding> {
    const original = await this.tokenizer.encode(text, null, options);
    const chars = [...text];
    const ids: number[] = [];
    const offsets: [number, number][] = [];
    const ranges = original.getOffsets();
    for (const [index, id] of original.getIds().entries()) {
      const [start, end] = ranges[index];
      const mapped = this.remapping[id];
      if (mapped >= 0) {
        ids.push(mapped);
        offsets.push([start, end]);
      } else for (let at = start; at < end; at++) {
        for (const token of await this.encodeCharacter(chars[at])) {
          ids.push(token);
          offsets.push([at, at + 1]);
        }
      }
    }
    return ids.length ? {ids, offsets, chars: chars.length}
      : {ids: [this.pad], offsets: [[0, 0]], chars: chars.length};
  }

  private async run(bucket: number, batch: Encoding[]) {
    const tokens = bucket || Math.ceil(Math.max(...batch.map(row => row.ids.length)) / 64) * 64;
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
    const session = await this.session(bucket);
    const {emissions} = await session.run({
      input_ids: tensor(ids, tokens), attention_mask: tensor(attention, tokens),
      char_to_token: tensor(aligned, chars), char_left_off: tensor(left, chars), char_right_off: tensor(right, chars),
    });
    if (!(emissions?.data instanceof Float32Array) || emissions.dims.join() !== [batch.length, chars, states].join()) {
      throw new Error('Qwen 输出形状不匹配。');
    }
    const data = emissions.data;
    return batch.map((row, index) => decode(data, index * chars * states, row.chars, this.crf));
  }

  private async split(text: string, size = 200): Promise<Prediction[]> {
    const chars = [...text];
    const overlap = Math.min(32, Math.floor(size / 4));
    const results: Prediction[] = [];
    for (let from = 0; from < chars.length;) {
      let to = Math.min(from + size, chars.length);
      if (to < chars.length) {
        for (let at = to - 1; at >= from + Math.floor(size / 2); at--) {
          if ('。！？；，'.includes(chars[at])) { to = at + 1; break; }
        }
      }
      const start = Math.max(0, from - overlap);
      const part = chars.slice(start, to + overlap).join('');
      const encoded = await this.encode(part);
      const cpu = this.device.backend === 'cpu';
      const spans = encoded.ids.length <= (cpu ? 512 : 256) ? (await this.run(cpu ? 0 : 256, [encoded]))[0]
        : await this.split(part, Math.floor(size / 2));
      for (const span of spans) {
        const a = start + span.start;
        const b = start + span.end;
        const center = Math.floor((a + b) / 2);
        if (from <= center && center < to) results.push({...span, start: a, end: b});
      }
      from = to;
    }
    return results;
  }

  async predict(texts: string[]) {
    const rows = await Promise.all(texts.map(text => this.encode(text)));
    const output: Prediction[][] = Array.from({length: rows.length}, () => []);
    const cpu = this.device.backend === 'cpu';
    const buckets = new Map<number, number[]>();
    for (const [index, row] of rows.entries()) {
      if (row.ids.length > (cpu ? 512 : 256)) {
        output[index] = await this.split(texts[index]);
        continue;
      }
      const bucket = cpu ? 0 : row.ids.length <= 64 ? 64 : 256;
      const batch = buckets.get(bucket) ?? [];
      batch.push(index);
      buckets.set(bucket, batch);
    }
    for (const [bucket, indices] of buckets) {
      for (let start = 0; start < indices.length; start += 8) {
        const batch = indices.slice(start, start + 8);
        const results = await this.run(bucket, batch.map(index => rows[index]));
        batch.forEach((index, offset) => { output[index] = results[offset]; });
      }
    }
    return output;
  }
}

export = {NativeQwen};

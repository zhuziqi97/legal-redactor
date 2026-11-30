import type { Predict } from '../engine/model.js';
import type { Plan, PlanBuilder, SourceValue } from '../engine/pipeline.js';
const { spawn } = require('node:child_process') as typeof import('node:child_process');
const { createInterface } = require('node:readline') as typeof import('node:readline');

type Message = {predict: string[]} | {plan: Plan; values: SourceValue[]} | {error: string};

function rulePlan(executable: string, predict: Predict, csvInput = false): PlanBuilder {
  return async (text, registry, doc, displays, reserved, areas) => {
    const child = spawn(executable, [], {stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true});
    const lines = createInterface({input: child.stdout, crlfDelay: Infinity});
    // Broken pipes can also emit an error after a write callback has already rejected.
    child.stdin.on('error', () => {});
    const exit = new Promise<Error | number | null>(resolve => {
      child.once('error', resolve);
      child.once('close', resolve);
    });
    const send = (value: unknown) => new Promise<void>((resolve, reject) => {
      child.stdin.write(JSON.stringify(value) + '\n', 'utf8', error => error ? reject(error) : resolve());
    });
    try {
      await send({text, registry, doc, displays, reserved: [...reserved], areas: Object.fromEntries(areas), csv_input: csvInput});
      for await (const line of lines) {
        const message = JSON.parse(line) as Message;
        if ('predict' in message) await send(await predict(message.predict, []));
        else if ('error' in message) throw new Error(message.error);
        else {
          child.stdin.end();
          const code = await exit;
          if (code !== 0) throw new Error('本地脱敏规则组件异常退出。');
          return message;
        }
      }
      const code = await exit;
      throw new Error('未收到本地脱敏规则的结果。' + (code instanceof Error ? code.message : ''));
    } finally {
      lines.close();
      child.stdin.destroy();
      if (child.exitCode === null && child.signalCode === null) child.kill();
    }
  };
}

export = { rulePlan };

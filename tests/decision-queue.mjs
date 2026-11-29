import assert from 'node:assert/strict';
import test from 'node:test';
import { createDecisionQueue } from '../src/decision-queue.ts';

test('确认请求按顺序展示并分别返回各自的选择', async () => {
  const displayed = [];
  const { ask, finish } = createDecisionQueue(decision => displayed.push(decision), () => displayed.push(null));
  const first = ask('第一项');
  const second = ask('第二项');
  const third = ask('第三项');
  assert.deepEqual(displayed, ['第一项']);
  finish(true);
  assert.equal(await first, true);
  assert.deepEqual(displayed, ['第一项', '第二项']);
  finish(false);
  assert.equal(await second, false);
  assert.deepEqual(displayed, ['第一项', '第二项', '第三项']);
  finish(true);
  assert.equal(await third, true);
  assert.equal(displayed.at(-1), null);
});

test('卸载时取消已展示和排队的请求', async () => {
  const displayed = [];
  const { ask, dispose } = createDecisionQueue(decision => displayed.push(decision), () => displayed.push(null));
  const first = ask('第一项');
  const second = ask('第二项');
  dispose();
  assert.deepEqual(await Promise.all([first, second, ask('第三项')]), [false, false, false]);
  assert.deepEqual(displayed, ['第一项', null]);
});

import assert from 'node:assert/strict';
import test from 'node:test';
import { restoreText } from '../build/engine/restore.js';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { readTextInput } from '../build/text-input.cjs';

async function tempText(t) {
  const directory = await mkdtemp(join(tmpdir(), 'redactor-text-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  return join(directory, 'original.txt');
}

test('主代号和有效别称代号均还原为当前映射的原文，保留其余字符', () => {
  const input = '😀【张某】已签收。\r\n\r\n\t【张某-微信昵称1】复核了【附件】。张某 [张某]\n【张某】';
  const groups = [{ code: '【张某】', primary: '张甲', occurrences: [{ replacement: '【张某-微信昵称1】' }] }];
  const { output, occurrences } = restoreText(input, groups);
  assert.equal(output, '😀张甲已签收。\r\n\r\n\t张甲复核了【附件】。张某 [张某]\n张甲');
  assert.deepEqual(occurrences.map(({ line, code, value }) => [line, code, value]), [
    [1, '【张某】', '张甲'], [3, '【张某-微信昵称1】', '张甲'], [3, '【附件】', null], [4, '【张某】', '张甲'],
  ]);
  for (const { start, end, code } of occurrences) assert.equal(input.slice(start, end), code);
  const changed = restoreText('【张某】', [{ ...groups[0], primary: '张乙' }]);
  assert.equal(changed.output, '张乙');
});

test('保留无法唯一匹配的代号，且插入的原文不参与第二轮替换', () => {
  const groups = [
    { code: '【共用】', primary: '张甲', occurrences: [] },
    { code: '【共用】', primary: '李乙', occurrences: [] },
    { code: '【甲】', primary: '取值【乙】', occurrences: [] },
    { code: '【乙】', primary: '其他原文', occurrences: [] },
  ];
  const { output, occurrences } = restoreText('【共用】、【甲】、【甲 】、【缺失', groups);
  assert.equal(output, '【共用】、取值【乙】、【甲 】、【缺失');
  assert.deepEqual(occurrences.map(row => row.value), [null, '取值【乙】', null]);
});

test('恢复 TXT 保留源文件换行，脱敏导入继续使用 LF', async t => {
  const input = Buffer.from('甲\r\n\r\n乙\r丙', 'utf8');
  const path = await tempText(t);
  await writeFile(path, input);
  assert.equal((await readTextInput(path, undefined, true)).text, '甲\r\n\r\n乙\r丙');
  assert.equal((await readTextInput(path)).text, '甲\n\n乙\n丙');
});

test('TXT 拒绝伪装的 PDF、ZIP、图片和无 BOM 的 NUL 二进制，保留 UTF-16 BOM', async t => {
  const path = await tempText(t);
  for (const input of [
    Buffer.from('%PDF-1.7'), Buffer.from('504b0304', 'hex'), Buffer.from('89504e470d0a1a0a', 'hex'),
    Buffer.from('ffd8ff', 'hex'), Buffer.from([65, 0, 66]),
  ]) {
    await writeFile(path, input);
    await assert.rejects(readTextInput(path), /不是纯文本/u);
  }
  await writeFile(path, Buffer.from('\ufeff甲', 'utf16le'));
  assert.deepEqual(await readTextInput(path), { text: '甲', encoding: 'utf-16le' });
});

test('GB18030 重读跨越流式块边界，避免损坏多字节字符', async t => {
  const path = await tempText(t);
  const lead = 'A'.repeat(65535);
  await writeFile(path, Buffer.concat([Buffer.from(lead), Buffer.from([0xd6, 0xd0]), Buffer.from('\r\nend')]));
  assert.deepEqual(await readTextInput(path), { requiresEncoding: true });
  assert.deepEqual(await readTextInput(path, 'gb18030'), { text: lead + '中\nend', encoding: 'gb18030' });
});

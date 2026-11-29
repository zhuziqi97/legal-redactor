import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, open, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { readWordInput, readWordFile } from '../build/word-input.cjs';
import { makeDocx, writeDocx } from './docx-fixture.cjs';

const paragraph = text => `<w:p><w:r><w:t>${text}</w:t></w:r></w:p>`;
const cell = text => `<w:tc>${paragraph(text)}</w:tc>`;

test('Word 正文与表格按出现顺序转为纯文本，保留空单元格和格内换行', async () => {
  const bytes = await makeDocx(
    '<w:p><w:r><w:t>材料</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>甲</w:t></w:r></w:p>'
    + `<w:tbl><w:tr>${cell('姓名')}${cell('金额')}${cell('备注')}</w:tr>`
    + `<w:tr>${cell('张甲')}${cell('6000')}${cell('')}</w:tr></w:tbl>`
    + paragraph('核对情况')
    + '<w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>'
    + paragraph('当事人信息') + '</w:tc></w:tr>'
    + `<w:tr>${cell('对方信息')}<w:tc>${paragraph('张甲')}${paragraph('账户尾号 1234')}</w:tc></w:tr></w:tbl>`
    + paragraph('正文结束。'),
  );
  assert.equal(await readWordInput(bytes),
    '材料甲\n\n姓名\t金额\t备注\n张甲\t6000\t\n\n核对情况\n\n当事人信息\n对方信息\n张甲\n账户尾号 1234\n\n正文结束。');
});

test('损坏的 DOCX 与没有正文的 DOCX 给出不同读取提示', async () => {
  await assert.rejects(readWordInput(Buffer.from('not a Word document')), /无法读取 DOCX/u);
  await assert.rejects(readWordInput(await makeDocx('<w:p/>')), /没有可识别的正文/u);
});

test('按路径提取 DOCX 正文可跳过大幅损坏的媒体条目', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'redactor-docx-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const path = join(directory, '扫描材料.docx');
  const mediaBytes = 256 * 1024 * 1024;
  await writeDocx(path, paragraph('扫描材料的正文'), { mediaBytes });
  const file = await open(path, 'r+');
  try {
    assert.ok((await file.stat()).size > mediaBytes);
    const prefix = Buffer.alloc(8192);
    const { bytesRead } = await file.read(prefix, 0, prefix.length, 0);
    const mediaStart = prefix.subarray(0, bytesRead).indexOf('word/media/image1.png');
    assert.ok(mediaStart > 0);
    // Deliberately invalidate the media CRC. No image data is needed to read the text.
    await file.write(Buffer.from([0xff]), 0, 1, mediaStart + 1024);
  } finally {
    await file.close();
  }
  assert.equal(await readWordFile(path), '扫描材料的正文');
});

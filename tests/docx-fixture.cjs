const { createWriteStream } = require('node:fs');
const { Writable } = require('node:stream');
const { TextReader, Uint8ArrayWriter, ZipWriter } = require('@zip.js/zip.js');

async function addParts(zip, body, mediaBytes = 0) {
  await zip.add('[Content_Types].xml', new TextReader(
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    + '</Types>',
  ));
  await zip.add('_rels/.rels', new TextReader(
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    + '</Relationships>',
  ));
  await zip.add('word/document.xml', new TextReader(
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    + `<w:body>${body}</w:body></w:document>`,
  ));
  if (mediaBytes) {
    const chunk = new Uint8Array(1024 * 1024);
    let remaining = mediaBytes;
    const image = new ReadableStream({
      pull(controller) {
        if (!remaining) {
          controller.close();
          return;
        }
        const bytes = Math.min(remaining, chunk.length);
        controller.enqueue(chunk.subarray(0, bytes));
        remaining -= bytes;
      },
    });
    await zip.add('word/media/image1.png', image, { level: 0 });
  }
}

async function makeDocx(body, { mediaBytes } = {}) {
  const zip = new ZipWriter(new Uint8ArrayWriter(), { useWebWorkers: false });
  await addParts(zip, body, mediaBytes);
  return Buffer.from(await zip.close());
}

async function writeDocx(path, body, { mediaBytes } = {}) {
  const zip = new ZipWriter(Writable.toWeb(createWriteStream(path)), { useWebWorkers: false });
  await addParts(zip, body, mediaBytes);
  await zip.close();
}

module.exports = { makeDocx, writeDocx };

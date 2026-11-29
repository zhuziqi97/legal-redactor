const { ZipWriter, Uint8ArrayWriter, TextReader } = require('@zip.js/zip.js');

async function suspiciousArchive(kind) {
  const zip = new ZipWriter(new Uint8ArrayWriter(), { useWebWorkers: false });
  if (kind === 'entries') {
    for (let index = 0; index < 256; index++) await zip.add('metadata/' + index, undefined, { directory: true });
    await zip.add('project.json', new TextReader('{}'));
  } else {
    const chunk = new Uint8Array(1024 * 1024).fill(32);
    let remaining = 129;
    const text = new ReadableStream({
      pull(controller) {
        if (remaining-- > 0) controller.enqueue(chunk);
        else controller.close();
      },
    });
    await zip.add('project.json', text);
  }
  return zip.close();
}

module.exports = { suspiciousArchive };

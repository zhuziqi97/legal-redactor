const { Reader } = require('@zip.js/zip.js') as typeof import('@zip.js/zip.js');
type FileHandle = import('node:fs/promises').FileHandle;

class FileZipReader extends Reader<FileHandle> {
  constructor(private file: FileHandle, size: number) {
    super(file);
    this.size = size;
  }

  async readUint8Array(index: number, length: number) {
    const buffer = Buffer.allocUnsafe(Math.max(0, Math.min(length, this.size - index)));
    let read = 0;
    while (read < buffer.length) {
      const { bytesRead } = await this.file.read(buffer, read, buffer.length - read, index + read);
      if (!bytesRead) break;
      read += bytesRead;
    }
    return buffer.subarray(0, read);
  }
}

export = { FileZipReader };

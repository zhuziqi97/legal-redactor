const { Worker } = require('node:worker_threads') as typeof import('node:worker_threads');
const { join } = require('node:path') as typeof import('node:path');

type Workspace = import('../engine/workspace-types.js').Workspace;
type WorkspaceView = import('../engine/workspace.js').WorkspaceView;
type ProjectProtection = import('./contract.js').ProjectProtection;
type ProjectRead = Awaited<ReturnType<typeof import('./project-storage.js').readProjectData>>;
type ProjectReadWithView = Extract<ProjectRead, { locked: true }> | (Exclude<ProjectRead, { locked: true }> & { view: WorkspaceView });
type ProjectStamp = Awaited<ReturnType<typeof import('./project-storage.js').writeProjectData>>;

function projectJob<Result>(job: import('./project-worker.js').ProjectJob): Promise<Result> {
  return new Promise((resolve, reject) => {
    const worker = new Worker(join(__dirname, 'project-worker.cjs'), { workerData: job });
    worker.once('message', (reply: { result: Result } | { error: string }) => {
      if ('error' in reply) reject(new Error(reply.error));
      else resolve(reply.result);
    });
    worker.once('error', reject);
    worker.once('exit', () => reject(new Error('项目操作已中断，请重试。')));
  });
}

function projectProtection(password: string) {
  return projectJob<ProjectProtection>({ op: 'protect', password });
}

function readProject(path: string, password?: string) {
  return projectJob<ProjectRead>({ op: 'read', path, password });
}

function readProjectView(path: string, password?: string) {
  return projectJob<ProjectReadWithView>({ op: 'read', path, password, view: true });
}

function writeProject(path: string, state: Workspace, protection?: ProjectProtection) {
  return projectJob<ProjectStamp>({ op: 'write', path, state, protection });
}

export = { projectProtection, readProject, readProjectView, writeProject };

import type { ProjectProtection } from './contract.js';
import type { Workspace } from '../engine/workspace-types.js';

const { parentPort, workerData } = require('node:worker_threads') as typeof import('node:worker_threads');
const { projectProtection, readProjectData, writeProjectData } = require('./project-storage.cjs') as typeof import('./project-storage.js');

export type ProjectJob = { op: 'protect'; password: string }
  | { op: 'read'; path: string; password?: string; view?: true }
  | { op: 'write'; path: string; state: Workspace; protection?: ProjectProtection };

async function run(job: ProjectJob) {
  switch (job.op) {
    case 'protect': return projectProtection(job.password);
    case 'write': return writeProjectData(job.path, job.state, job.protection);
    case 'read': {
      const project = await readProjectData(job.path, job.password);
      if (!job.view || 'locked' in project) return project;
      const { runWorkspace } = await (import('./engine/workspace.js' as string) as Promise<typeof import('../engine/workspace.js')>);
      const { view } = await runWorkspace(project.state, { op: 'view' });
      return { ...project, view };
    }
  }
}

void run(workerData).then(
  result => parentPort!.postMessage({ result }),
  (error: Error) => parentPort!.postMessage({ error: error.message }),
);

import { viewMaterial } from './review.js';
import { lineNumber, slice } from './text.js';
import type { Material, Occurrence, Row, Workspace } from './workspace-types.js';

export function occurrence(doc: Material, row: Pick<Row, 'start' | 'end'> & Partial<Row>): Occurrence {
  const {start, end} = row;
  const {text} = doc;
  return {
    materialId: doc.id, title: doc.title, itemId: row.id ?? null, start, end, line: lineNumber(text, start),
    original: slice(text, start, end), before: slice(text, Math.max(0, start - 22), start).split('\n').at(-1)!,
    after: slice(text, end, end + 25).split('\n')[0], replacement: row.replacement ?? '',
    group: row.group ?? null, action: row.action ?? null,
  };
}

function materialSummary(doc: Material, output: string, pending: number) {
  return {id: doc.id, title: doc.title, revision: doc.revision ?? 1,
    status: doc.decisions ? 'ready' as const : 'unrecognized' as const, pending,
    exportState: doc.exported == null ? null : doc.exported === output ? 'current' as const : 'changed' as const};
}

export function materialView(doc: Material) {
  const result = viewMaterial(doc);
  const pending = result.items.reduce((count, row) => count + Number(row.action === 'review'), 0);
  return {...materialSummary(doc, result.output, pending), text: doc.text, ...result, previousOutput: doc.previousOutput ?? null};
}

export function workspaceView(state: Workspace) {
  const groups = Object.fromEntries(Object.entries(state.groups).map(([id, group]) =>
    [id, {...group, occurrences: [] as Occurrence[]}]));
  const documents = [];
  const pending: Occurrence[] = [];
  let current: ReturnType<typeof materialView> | null = null;
  for (const doc of state.materials) {
    const result = viewMaterial(doc);
    let count = 0;
    for (const row of result.items) {
      if (row.action === 'review') {
        pending.push(occurrence(doc, row));
        count++;
      } else if (row.group) groups[row.group].occurrences.push(occurrence(doc, row));
    }
    const summary = materialSummary(doc, result.output, count);
    documents.push(summary);
    if (doc.id === state.activeId) current = {...summary, text: doc.text, ...result, previousOutput: doc.previousOutput ?? null};
  }
  return {documents, current, groups: Object.values(groups), pending, canUndo: state.undo !== null, revision: state.revision};
}

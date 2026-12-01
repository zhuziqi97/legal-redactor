import type { MaterialItem, viewMaterial } from './review.js';
import { keyOf, lineNumber, slice, type Span } from './text.js';
import type { Change, Material, Row, Workspace } from './workspace-types.js';

export function compactAdjustment(state: Workspace, change: Change, sources: ReturnType<typeof sourceImpacts>,
  materials: ReturnType<typeof adjustmentImpact>[]) {
  if (sources.some(source => source.nextPrimary !== undefined)) return false;
  const changes = materials.reduce((count, material) => count + material.changes.length, 0);
  if (change.mode === 'keep') return change.positions?.length === 1 && changes <= 1;
  if (change.mode !== 'editMapping' || change.resolution || change.addPositions?.length || change.rebindPositions?.length) return false;
  const positions = change.positions ?? [];
  if (!positions.length) return true;
  if (positions.length !== 1 || changes > 1) return false;
  const [range] = positions;
  const group = state.groups[change.groupId!];
  const doc = state.materials.find(item => item.id === range.materialId);
  return !!group && !!doc && !doc.decisions?.some(row =>
    row.id !== range.itemId && row.start < range.end && range.start < row.end)
    && (change.code === group.code || `【${change.code}】` === group.code
      || state.materials.reduce((count, item) => count + (item.decisions?.filter(row => row.group === group.id).length ?? 0), 0) === 1);
}

const maskedRanges = (rows: Row[]): Span[] => rows.filter(row => row.action !== 'keep').map(row => [row.start, row.end]);

function restoredRanges(before: Span[], after: Span[]) {
  const restored: Span[] = [];
  let index = 0;
  for (const [start, end] of before) {
    while (index < after.length && after[index][1] <= start) index++;
    let cursor = start;
    let next = index;
    while (next < after.length && after[next][0] < end) {
      const [left, right] = after[next++];
      if (left > cursor) restored.push([cursor, left]);
      cursor = Math.max(cursor, right);
    }
    if (cursor < end) restored.push([cursor, end]);
  }
  return restored;
}

function outputOffset(items: MaterialItem[], offset: number) {
  const row = items.findLast(item => item.end <= offset);
  return row ? offset + row.output_end - row.end : offset;
}

export function adjustmentImpact(doc: Material, before: ReturnType<typeof viewMaterial>, after: ReturnType<typeof viewMaterial>) {
  const old = new Map(before.items.map(row => [keyOf(row.start, row.end), row]));
  const next = new Map(after.items.map(row => [keyOf(row.start, row.end), row]));
  const intervals: Span[] = [];
  const ranges = [...new Set([...old.keys(), ...next.keys()])].flatMap(key => {
    const a = old.get(key);
    const b = next.get(key);
    if (a?.action === b?.action && a?.replacement === b?.replacement && a?.group === b?.group) return [];
    const row = a ?? b!;
    return [[row.start, row.end] as Span];
  }).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  for (const [start, end] of ranges) {
    const previous = intervals.at(-1);
    if (previous && start < previous[1]) previous[1] = Math.max(end, previous[1]);
    else intervals.push([start, end]);
  }

  const restored = restoredRanges(maskedRanges(before.items), maskedRanges(after.items));
  const changes = intervals.map(([start, end]) => {
    let cursor = outputOffset(after.items, start);
    const newEnd = outputOffset(after.items, end);
    const oldStart = outputOffset(before.items, start);
    const oldEnd = outputOffset(before.items, end);
    const parts: {text: string; restored?: true}[] = [];
    for (const [a, b] of restored) {
      if (start > a || b > end) continue;
      const left = outputOffset(after.items, a);
      const right = outputOffset(after.items, b);
      if (left > cursor) parts.push({text: slice(after.output, cursor, left)});
      parts.push({text: slice(after.output, left, right), restored: true});
      cursor = right;
    }
    if (cursor < newEnd) parts.push({text: slice(after.output, cursor, newEnd)});
    return {start, end, line: lineNumber(doc.text, start), before: slice(before.output, oldStart, oldEnd), after: parts};
  });
  const affectsOutput = before.output !== after.output || ranges.length > 0
    && JSON.stringify(before.items.map(row => [row.start, row.end, row.action, row.type])) !==
      JSON.stringify(after.items.map(row => [row.start, row.end, row.action, row.type]));
  return {materialId: doc.id, title: doc.title, changes, affectsOutput, removedCount: [...old.keys()].filter(key => !next.has(key)).length,
    restoredCount: restored.length};
}

export function sourceImpacts(before: Workspace, after: Workspace, destination?: string) {
  function originals(state: Workspace) {
    const grouped = new Map<string, string[]>();
    for (const doc of state.materials) {
      for (const row of doc.decisions ?? []) {
        if (row.action !== 'replace' || !row.group) continue;
        if (!grouped.has(row.group)) grouped.set(row.group, []);
        grouped.get(row.group)!.push(row.original);
      }
    }
    return grouped;
  }
  const next = originals(after);
  return [...originals(before)].flatMap(([id, originals]) => {
    const group = before.groups[id];
    const remaining = next.get(id) ?? [];
    const primary = after.groups[id]?.primary;
    const changed = primary !== undefined && primary !== group.primary;
    if (!changed && (id === destination || remaining.length >= originals.length)) return [];
    return [{
      id, code: group.code, primary: group.primary, moved: Math.max(0, originals.length - remaining.length),
      remaining: remaining.length, nextPrimary: changed ? primary : undefined,
      terms: changed && !remaining.includes(group.primary) ? [...new Set(remaining)] : [],
    }];
  });
}

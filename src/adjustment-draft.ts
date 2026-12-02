import { computed, ref, shallowRef, watch, type Ref } from 'vue';
import type { Change as EngineChange, TargetCodeChoice } from '../engine/workspace-types';
import { positionKey, prettyError, type Adjustment, type AdjustmentPreviewResult, type Issue, type Occurrence,
  type RangeSuggestion, type Term, type Workspace } from './model';

export type Change = Omit<EngineChange, 'positions' | 'rebindPositions' | 'addPositions'> & {
  positions?: Occurrence[]; rebindPositions?: Occurrence[]; addPositions?: Occurrence[]; term?: Term;
};

function positionPayload({ materialId, itemId, start, end }: Occurrence) {
  return { materialId, itemId, start, end };
}

export function changePayload(change: Change): EngineChange {
  const { positions, rebindPositions, addPositions, term, alias, targetCodes, ...details } = change;
  return {
    ...details,
    ...(positions ? { positions: positions.map(positionPayload) } : {}),
    ...(rebindPositions ? { rebindPositions: rebindPositions.map(positionPayload) } : {}),
    ...(addPositions ? { addPositions: addPositions.map(positionPayload) } : {}),
    ...(term ? { term: { original: term.original } } : {}),
    ...(alias ? { alias: { original: alias.original, code: alias.code } } : {}),
    ...(targetCodes ? {targetCodes: {...targetCodes}} : {}),
  };
}

export function useAdjustmentDraft(workspace: Readonly<Ref<Workspace>>, busy: Ref<boolean>,
  selectedType: () => string | undefined, clearRange: () => void) {
  const api = window.redaction;
  const previewing = ref(false);
  const draft = ref<Adjustment | null>(null);
  const draftKey = ref(0);
  const previewReply = shallowRef<{ key: string; scope: string; result: AdjustmentPreviewResult }>();
  const mergeReply = shallowRef<{ key: string; issue: Issue }>();
  const suggestionReply = shallowRef<{
    key: string; rows: RangeSuggestion[]; unmasked: Occurrence[]; code: string; error?: string;
  }>();
  const editVersion = ref(0);
  const suggestionsKey = computed(() => {
    const edit = draft.value?.originalEdit;
    return edit && edit.value.trim() && (edit.value !== edit.base || draft.value?.supplement)
      ? JSON.stringify([draftKey.value, workspace.value.revision, editVersion.value]) : '';
  });
  const visibleSuggestions = computed(() => suggestionsKey.value && suggestionsKey.value === suggestionReply.value?.key
    ? suggestionReply.value : null);
  const overlapsEdit = (row: Occurrence, edits: Record<string, Occurrence>) => Object.values(edits).some(edit =>
    row.materialId === edit.materialId && row.start < edit.end && edit.start < row.end);
  const availableAdditions = computed(() => visibleSuggestions.value?.unmasked.filter(row =>
    !overlapsEdit(row, draft.value!.edits)) ?? []);
  const sameWordGroups = computed(() => {
    const active = draft.value;
    const edit = active?.originalEdit;
    if (!active || !edit || edit.value === edit.base) return [];
    return workspace.value.groups.filter(group => group.id !== active.groupId &&
      (group.primary === edit.value || group.occurrences.some(row => row.original === edit.value)));
  });
  const sameWordTarget = computed(() => {
    const active = draft.value;
    if (!active || active.sameWordChoice === 'retain') return;
    return sameWordGroups.value.find(group => group.id === active.sameWordChoice) ?? sameWordGroups.value[0];
  });
  const picked = computed(() => draft.value?.rows.filter(row => draft.value!.chosen.has(positionKey(row))) || []);
  function recoveryTerms(values: Record<string, string>): Record<string, Term> {
    return Object.fromEntries(Object.entries(values).filter(([, original]) => original).map(([id, original]) => [id, {original}]));
  }
  const draftChange = computed<Change | null>(() => {
    const active = draft.value;
    if (!active) return null;
    const targetCodes = active.targetCodes;
    const primaries = recoveryTerms(active.primaries);
    if (active.mode === 'merge') {
      return active.resolution?.targetId ? {mode: 'merge', groupId: active.groupId, targetId: active.resolution.targetId, targetCodes, primaries} : null;
    }
    if (active.mode === 'primary' && active.recoveryOriginal) {
      return {mode:'primary', groupId:active.groupId, term:{original:active.recoveryOriginal}};
    }
    if (active.mode === 'edit') {
      if (suggestionsKey.value && (!visibleSuggestions.value || visibleSuggestions.value.error)) return null;
      const item = workspace.value.groups.find(group => group.id === active.groupId);
      const positions = Object.values(active.edits);
      const available = new Set(availableAdditions.value.map(positionKey));
      const addPositions = active.additions.filter(row => available.has(positionKey(row)));
      const hasPositions = positions.length > 0 || addPositions.length > 0;
      const wordChanged = active.originalEdit?.value !== active.originalEdit?.base;
      const code = sameWordTarget.value && active.resolution?.mode !== 'retain' ? item?.code : active.code.trim();
      if (!item || !code || !hasPositions && (wordChanged || code === item.code || `【${code}】` === item.code)) return null;
      const target = sameWordTarget.value;
      const resolution = active.resolution ?? (hasPositions && (sameWordGroups.value.length || active.supplement && !wordChanged)
        ? target ? {mode: 'selected' as const, targetId: target.id} : {mode: 'retain' as const} : null);
      return { mode: 'editMapping', groupId: active.groupId, positions, code, primaries, targetCodes,
        ...(addPositions.length ? {addPositions} : {}),
        ...(resolution ? {resolution: {...resolution}} : {}) };
    }
    if (!picked.value.length || (active.mode === 'bind' && !active.groupId)) return null;
    const mode = active.mode === 'remove' ? active.keep ? 'keep' : 'review' : active.mode;
    return {
      mode, positions: picked.value, primaries, targetCodes,
      ...(mode === 'create' ? { type: active.type, code: active.code,
        ...(active.resolution ? { resolution: { ...active.resolution } } : {}) } : {}),
      ...(mode === 'bind' ? { groupId: active.groupId } : {}),
    };
  });
  const previewKey = computed(() => draftChange.value
    ? JSON.stringify([draftKey.value, workspace.value.revision, changePayload(draftChange.value)]) : '');
  const visibleImpact = computed(() => previewKey.value && previewKey.value === previewReply.value?.key
    ? previewReply.value.result : null);
  const conflictSelection = computed(() => {
    if (!draft.value || !['edit', 'create'].includes(draft.value.mode) || !draftChange.value) return '';
    const { resolution: _resolution, rebindPositions: _rebind, primaries: _primaries, targetCodes: _codes, ...selection } = changePayload(draftChange.value);
    return JSON.stringify([draftKey.value, selection]);
  });
  const mergeKey = computed(() => conflictSelection.value ? JSON.stringify([workspace.value.revision, conflictSelection.value]) : '');
  const mergePrompt = computed(() => mergeKey.value === mergeReply.value?.key ? mergeReply.value.issue : null);
  let lastConflictSelection = '';
  watch(conflictSelection, selection => {
    if (!selection) return;
    if (lastConflictSelection && selection !== lastConflictSelection && draft.value) draft.value.resolution = null;
    lastConflictSelection = selection;
  });
  const transferScope = computed(() => {
    if (!draftChange.value) return '';
    const {primaries: _primaries, targetCodes: _codes, ...choice} = changePayload(draftChange.value);
    return JSON.stringify([draftKey.value, workspace.value.revision, choice]);
  });
  const previewSources = computed(() => {
    const reply = previewReply.value;
    return reply?.scope === transferScope.value && 'preview' in reply.result ? reply.result.preview.sources : [];
  });
  const codeChoiceReply = shallowRef<{ scope: string; choices: TargetCodeChoice[] }>();
  const targetCodeChoices = computed(() => codeChoiceReply.value?.scope === transferScope.value ? codeChoiceReply.value.choices : []);
  watch(() => [draftKey.value, draft.value?.groupId, draft.value?.resolution?.targetId, sameWordTarget.value?.id], (next, previous) => {
    if (draft.value && next.some((value, index) => value !== previous[index])) draft.value.targetCodes = {};
  });

  function makeDraft(mode: Adjustment['mode'], options: Partial<Adjustment> = {}) {
    draftKey.value++;
    draft.value = {
      mode, title: '新建映射', groupId: '', fixedTarget: false, type: selectedType() || 'person',
      code: '', query: '', scope: 'all', rows: [], searchKeys: new Set(), chosen: new Set(), primaries: {}, targetCodes: {}, keep: false,
      edits: {}, additions: [], sameWordChoice: '', resolution: null,
      error: '', issue: null, searched: false, ...options,
    };
    return draft.value;
  }
  function setOriginal(value: string) {
    const active = draft.value;
    const edit = active?.originalEdit;
    if (!active || !edit || value === edit.value) return;
    edit.value = value;
    editVersion.value++;
    clearRange();
    edit.manual = {};
    edit.chosenByUser.clear();
    active.edits = {};
    active.additions = [];
    active.sameWordChoice = '';
    active.resolution = null;
    active.chosen.clear();
    active.error = '';
    active.issue = null;
  }
  function register(active: Adjustment, rows: Occurrence[], choose = false) {
    const indexed = new Map(active.rows.map(row => [positionKey(row), row]));
    for (const row of rows) {
      const key = positionKey(row);
      indexed.set(key, row);
      if (choose) active.chosen.add(key);
    }
    active.rows = [...indexed.values()];
  }

  watch([suggestionsKey, busy], ([key, locked], _, onCleanup) => {
    if (!key || locked || suggestionReply.value?.key === key) return;
    const timer = setTimeout(async () => {
      const active = draft.value;
      const edit = active?.originalEdit;
      if (!active?.groupId || !edit || busy.value || suggestionsKey.value !== key || suggestionReply.value?.key === key) return;
      try {
        const word = edit.value;
        const changed = word !== edit.base;
        const words = new Set([word]);
        if (!changed && active.supplement === 'group') for (const row of active.rows) words.add(row.original);
        const [rows, unmasked, code] = await Promise.all([
          changed ? api.engine({ op: 'editSuggestions', groupId: active.groupId, text: word,
            original: edit.base, ...(edit.origin ? { origin: positionPayload(edit.origin) } : {}) }) : [],
          api.engine({op: 'searchUnmasked', words: [...words]}),
          changed ? api.engine({op: 'suggest', type: active.type, text: word}) : '',
        ]);
        if (suggestionsKey.value !== key) return;
        const visible = new Set(active.rows.map(positionKey));
        const edits: Record<string, Occurrence> = {};
        for (const row of rows) {
          const at = positionKey(row.original);
          if (!visible.has(at)) continue;
          if (edit.chosenByUser.has(at) || edit.manual[at]) {
            const chosen = active.edits[at];
            if (chosen && [edit.manual[at], ...row.candidates.map(item => item.position)].some(position =>
              position && positionKey(position) === positionKey(chosen))) edits[at] = chosen;
          } else if (row.candidates.length === 1 && row.candidates[0].clear) {
            edits[at] = row.candidates[0].position;
          }
        }
        active.edits = edits;
        suggestionReply.value = { key, rows, unmasked, code };
      } catch (error) {
        if (suggestionsKey.value === key) suggestionReply.value = { key, rows: [], unmasked: [], code: '', error: prettyError(error) };
      }
    }, 120);
    onCleanup(() => clearTimeout(timer));
  });

  watch([previewKey, busy], ([key, locked], _, onCleanup) => {
    if (!key || locked || previewReply.value?.key === key) return;
    const timer = setTimeout(async () => {
      const change = draftChange.value;
      if (!change || busy.value || previewKey.value !== key || previewReply.value?.key === key) return;
      const conflictKey = mergeKey.value;
      const scope = transferScope.value;
      previewing.value = true;
      busy.value = true;
      try {
        const result = await api.engine({ op: 'previewAdjustment', change: changePayload(change) });
        previewReply.value = { key, scope, result };
        if ('issue' in result && result.issue.merge) mergeReply.value = { key: conflictKey, issue: result.issue };
        if ('issue' in result && result.issue.targetCodeChoices) {
          const choices = new Map(targetCodeChoices.value.map(choice => [choice.original, choice]));
          for (const choice of result.issue.targetCodeChoices) choices.set(choice.original, choice);
          codeChoiceReply.value = {scope, choices: [...choices.values()]};
        }
      } catch (error) {
        previewReply.value = { key, scope, result: { error: prettyError(error) } };
      } finally {
        previewing.value = false;
        busy.value = false;
      }
    }, 120);
    onCleanup(() => clearTimeout(timer));
  });

  return { draft, draftKey, draftChange, picked, visibleImpact, visibleSuggestions, availableAdditions,
    sameWordGroups, sameWordTarget, mergePrompt, previewSources,
    previewing, targetCodeChoices, makeDraft, setOriginal, register };
}

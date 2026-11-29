import { computed, ref, shallowRef, watch, type Ref } from 'vue';
import type { RedactionAPI } from '../electron/contract';
import type { Change as EngineChange, TargetCodeChoice } from '../engine/workspace-types';
import { positionKey, prettyError, type Adjustment, type AdjustmentPreviewResult, type Issue, type Occurrence,
  type RangeSuggestion, type Term, type Workspace } from './model';

export type Change = Omit<EngineChange, 'positions' | 'rebindPositions'> & { positions?: Occurrence[]; rebindPositions?: Occurrence[]; term?: Term };

function positionPayload({ materialId, itemId, start, end }: Occurrence) {
  return { materialId, itemId, start, end };
}

export function changePayload(change: Change): EngineChange {
  const { positions, rebindPositions, term, alias, targetCodes, ...details } = change;
  return {
    ...details,
    ...(positions ? { positions: positions.map(positionPayload) } : {}),
    ...(rebindPositions ? { rebindPositions: rebindPositions.map(positionPayload) } : {}),
    ...(term ? { term: { original: term.original } } : {}),
    ...(alias ? { alias: { original: alias.original, code: alias.code } } : {}),
    ...(targetCodes ? {targetCodes: {...targetCodes}} : {}),
  };
}

export function useAdjustmentDraft(workspace: Readonly<Ref<Workspace>>, busy: Ref<boolean>,
  run: RedactionAPI['engine'], selectedType: () => string | undefined, clearRange: () => void) {
  const api = window.redaction;
  const previewing = ref(false);
  const suggesting = ref(false);
  const draft = ref<Adjustment | null>(null);
  const draftKey = ref(0);
  const previewReply = shallowRef<{ key: string; scope: string; result: AdjustmentPreviewResult }>();
  const mergeReply = shallowRef<{ key: string; issue: Issue }>();
  const suggestionReply = shallowRef<{ key: string; rows: RangeSuggestion[]; error?: string }>();
  const suggestionsKey = computed(() => {
    const edit = draft.value?.originalEdit;
    return edit && edit.value.trim() && edit.value !== edit.base
      ? JSON.stringify([draftKey.value, workspace.value.revision, edit.value]) : '';
  });
  const visibleSuggestions = computed(() => suggestionsKey.value && suggestionsKey.value === suggestionReply.value?.key
    ? suggestionReply.value : null);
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
    if (active.mode === 'rename') {
      const code = active.code.trim();
      const saved = workspace.value.groups.find(item => item.id === active.groupId)?.code;
      return code && code !== saved && `【${code}】` !== saved ? {mode:'rename', groupId:active.groupId, code} : null;
    }
    if (active.mode === 'edit') {
      const item = workspace.value.groups.find(group => group.id === active.groupId);
      const positions = Object.values(active.edits);
      if (!item || !positions.length) return null;
      return { mode: 'editMapping', groupId: active.groupId, positions, code: item.code, primaries, targetCodes,
        ...(active.resolution ? { resolution: { ...active.resolution } } : {}) };
    }
    if (!picked.value.length || (active.mode === 'bind' && !active.groupId)) return null;
    const mode = active.mode === 'remove' ? active.keep ? 'keep' : 'review' : active.mode;
    return {
      mode, positions: picked.value, primaries, targetCodes,
      ...(mode === 'create' ? { type: active.type, code: active.code,
        ...(active.resolution ? { resolution: { ...active.resolution } } : {}) } : {}),
      ...(mode === 'bind' ? { groupId: active.groupId, ...(active.alias ? {alias: active.alias} : {}) } : {}),
    };
  });
  const previewKey = computed(() => draftChange.value
    ? JSON.stringify([draftKey.value, workspace.value.revision, changePayload(draftChange.value)]) : '');
  const visibleImpact = computed(() => previewKey.value && previewKey.value === previewReply.value?.key
    ? previewReply.value.result : null);
  const mergeKey = computed(() => {
    if (!draft.value || !['edit', 'create'].includes(draft.value.mode) || !draftChange.value) return '';
    const { resolution: _resolution, rebindPositions: _rebind, primaries: _primaries, targetCodes: _codes, ...selection } = changePayload(draftChange.value);
    return JSON.stringify([draftKey.value, workspace.value.revision, selection]);
  });
  const mergePrompt = computed(() => mergeKey.value === mergeReply.value?.key ? mergeReply.value.issue : null);
  watch(mergeKey, () => { if (draft.value) draft.value.resolution = null; });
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
  watch(() => [draftKey.value, draft.value?.groupId, draft.value?.resolution?.targetId], (next, previous) => {
    if (draft.value && next.some((value, index) => value !== previous[index])) draft.value.targetCodes = {};
  });

  function makeDraft(mode: Adjustment['mode'], options: Partial<Adjustment> = {}) {
    draftKey.value++;
    draft.value = {
      mode, title: '新建映射', groupId: '', fixedTarget: false, type: selectedType() || 'person',
      code: '', query: '', scope: 'all', rows: [], searchKeys: new Set(), chosen: new Set(), primaries: {}, targetCodes: {}, keep: false,
      edits: {}, resolution: null,
      error: '', issue: null, searched: false, ...options,
    };
    return draft.value;
  }
  function setOriginal(value: string) {
    const active = draft.value;
    const edit = active?.originalEdit;
    if (!active || !edit || value === edit.value) return;
    edit.value = value;
    clearRange();
    edit.manual = {};
    active.edits = {};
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
      suggesting.value = true;
      try {
        const rows = await run({ op: 'editSuggestions', groupId: active.groupId, text: edit.value,
          original: edit.base, ...(edit.origin ? { origin: positionPayload(edit.origin) } : {}) });
        if (suggestionsKey.value !== key) return;
        suggestionReply.value = { key, rows };
        if (edit.origin && rows.length === 1) {
          const row = rows[0];
          const at = positionKey(row.original);
          if (row.candidates.length === 1 && row.candidates[0].clear && !edit.manual[at]) active.edits[at] = row.candidates[0].position;
        }
      } catch (error) {
        if (suggestionsKey.value === key) suggestionReply.value = { key, rows: [], error: prettyError(error) };
      } finally {
        suggesting.value = false;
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

  return { draft, draftKey, draftChange, picked, visibleImpact, visibleSuggestions, mergePrompt, previewSources,
    previewing, suggesting, targetCodeChoices, makeDraft, setOriginal, register };
}

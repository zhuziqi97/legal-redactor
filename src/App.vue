<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, shallowRef } from 'vue';
import AdjustmentPanel from './components/AdjustmentPanel.vue';
import DocumentReader from './components/DocumentReader.vue';
import DecisionDialog from './components/DecisionDialog.vue';
import MaterialSidebar from './components/MaterialSidebar.vue';
import ReviewPanel from './components/ReviewPanel.vue';
import ProjectDialogs from './components/ProjectDialogs.vue';
import MappingTargetPicker from './components/MappingTargetPicker.vue';
import type { MappingCategory } from './mapping-search';
import { useAnalysisQueue } from './analysis-queue';
import { changePayload, useAdjustmentDraft, type Change } from './adjustment-draft';
import { useMaterialImport } from './material-import';
import { useSourceEdit } from './source-edit';
import RestoreWorkspace from './components/RestoreWorkspace.vue';
import type { MappingScope, Preferences, SettingsSection, UpdateStatus } from '../engine/preferences';
import { positionKey, prettyError, recoveryChoicesComplete, type Adjustment, type Evidence,
  type Group, type Issue, type Occurrence, type Span, type ViewOptions, type Workspace } from './model';
import { indexText } from './positions';
import type { EngineRequest } from '../electron/contract';

const api = window.redaction;
const workspace = shallowRef<Workspace>({ documents: [], groups: [], current: null, pending: [], canUndo: false, revision: 0 });
const workspaceTabs = [{ id: 'redact', label: '脱敏' }, { id: 'restore', label: '恢复' }] as const;
type WorkspaceMode = (typeof workspaceTabs)[number]['id'];
const mode = ref<WorkspaceMode>('redact');
const viewOptions = shallowRef<ViewOptions>();
const updateVersion = ref('');
function applyUpdate(status: UpdateStatus) {
  if (status.kind === 'available') updateVersion.value = status.version;
  else if (status.kind === 'current' || status.kind === 'unavailable') updateVersion.value = '';
}
onUnmounted(api.onUpdateStatus(applyUpdate));
void api.settingsInfo().then(({ update }) => applyUpdate(update)).catch(() => {});
const material = computed(() => workspace.value.current);
const showReview = computed(() => !!material.value || workspace.value.groups.length > 0 || workspace.value.canUndo);
const ready = computed(() => material.value?.status === 'ready');
const collapsed = ref(false);
const mappingScope = ref<MappingScope>('all');
const reviewCategory = ref<MappingCategory>('all');
function applyPreferences(settings: Preferences, reset: boolean) {
  if (reset || !viewOptions.value) {
    collapsed.value = settings.usage.sidebarCollapsed;
    mappingScope.value = settings.usage.mappingScope;
  }
  viewOptions.value = settings.view;
}
onUnmounted(api.onPreferencesChanged(({ settings }, reset) => applyPreferences(settings, reset)));
const busy = ref(true);
const openingMaterial = ref(false);
const analysis = useAnalysisQueue(workspace, adopt, announce);
const { scanning, queued, scanPhases, scanErrors, identify, cancelScan, removeFromQueue } = analysis;
const selected = ref<number | null>(null);
const clicked = ref<number | null>(null);
const selection = ref<Span | null>(null);
const selectedItem = computed(() => material.value?.items.find(row => row.id === selected.value));
const quickItem = computed(() => material.value?.items.find(row => row.id === clicked.value));
const overlap = computed(() => {
  const span = selection.value;
  if (!span) return [];
  return material.value?.items.filter(row => span.start < row.end && row.start < span.end) || [];
});
const rangeTarget = computed(() => overlap.value[0]?.id ?? quickItem.value?.id);
const originalText = computed(() => material.value?.text ?? '');
const originalIndex = computed(() => indexText(originalText.value));
const selectedText = computed(() => selection.value
  ? originalIndex.value.slice(selection.value.start, selection.value.end) : '');
const readySelection = computed(() => ready.value && (selection.value || quickItem.value));
const rangeFor = ref<{ materialId: string; id: number } | null>(null);
const { draft, draftKey, draftChange, picked, visibleImpact, visibleSuggestions, availableAdditions, sameWordGroups,
  sameWordTarget, mergePrompt, previewSources,
  previewing, targetCodeChoices, makeDraft, setOriginal, register } =
  useAdjustmentDraft(workspace, busy, () => quickItem.value?.type, () => { rangeFor.value = null; });
const pendingOutput = computed(() => {
  const active = draft.value;
  const id = material.value?.id;
  if (id && rangeFor.value?.materialId === id && selection.value) return true;
  if (!active || !id) return false;
  const impact = visibleImpact.value;
  if (impact && 'preview' in impact) return impact.preview.materials.some(doc => doc.materialId === id && doc.affectsOutput);
  if (picked.value.some(row => row.materialId === id)) return true;
  const change = draftChange.value;
  if (!change) return false;
  if (change.positions?.some(row => row.materialId === id) || change.addPositions?.some(row => row.materialId === id)) return true;
  if (active.mode !== 'edit' && active.mode !== 'merge') return false;
  const code = workspace.value.groups.find(item => item.id === active.groupId)?.code;
  if (active.mode === 'edit' && (change.code === code || `【${change.code}】` === code)) return false;
  return workspace.value.groups.find(item => item.id === active.groupId)?.occurrences.some(row => row.materialId === id) ?? false;
});
const { sourceEdit, sourceDirty, sourceError, revising, discardSourceDialog, confirmSourceDiscard,
  beginSourceEdit, endSourceEdit, applySourceEdit } = useSourceEdit({
  material, busy, analysis, adjustmentOpen: () => !!draft.value || !!rangeFor.value, clearQuick, run, adopt, announce,
});
const canOutput = computed(() => !busy.value && ready.value && !sourceEdit.value && !pendingOutput.value);
const issues = ref<Issue[]>([]);
const notice = ref({ text: '', error: false });
const reader = ref<InstanceType<typeof DocumentReader>>();
const review = ref<InstanceType<typeof ReviewPanel>>();
const unavailableDeviceDialog = ref<InstanceType<typeof DecisionDialog>>();
const syncRangeDialog = ref<InstanceType<typeof DecisionDialog>>();
const projectDialogs = ref<InstanceType<typeof ProjectDialogs>>();
const projectBusy = computed(() => projectDialogs.value?.projectBusy ?? false);
const materialDialog = ref<HTMLDialogElement>();
const materialEdit = reactive({action:'rename' as 'rename' | 'delete', id:'', title:'', error:''});
const { importDialog, inputText, input, importFilename, openingImport, extractingWord, importEncodingTitle,
  importError, importPreview, previewText, showImport, pickFile, cancelImport, readSimplifiedChinese, clearImport, pasteInstead } =
  useMaterialImport(busy, clearQuick);
const groupDialog = ref<HTMLDialogElement>();
const groupAction = ref<'merge' | 'delete'>('merge');
const groupDialogId = ref('');
const group = computed(() => workspace.value.groups.find(item => item.id === groupDialogId.value));
const groupRows = computed(() => group.value?.occurrences ?? []);
const targetId = computed({
  get: () => draft.value?.resolution?.targetId ?? '',
  set: id => { if (draft.value?.mode === 'merge') draft.value.resolution = id ? {mode: 'whole', targetId: id} : null; },
});
const groupError = ref('');
const mergeReferences = computed(() => group.value ? [group.value.primary, ...new Set(group.value.occurrences.map(row => row.original))] : []);
const mergeTargets = computed(() => workspace.value.groups.filter(candidate => candidate.id !== group.value?.id));
const groupImpact = computed(() => `影响 ${new Set(groupRows.value.map(row => row.materialId)).size} 份材料、${groupRows.value.length} 处`);
const evidence = computed(() => material.value?.evidence.find(link => {
  const row = quickItem.value;
  return row && (link.object_start === row.start || row.definitions?.includes(link.start) || row.sourceDefinitions?.includes(link.start));
}));
let timer: ReturnType<typeof setTimeout> | undefined;
onUnmounted(() => clearTimeout(timer));

function announce(text = '', error = false, brief = false) {
  clearTimeout(timer);
  notice.value = { text, error };
  if (brief) timer = setTimeout(() => { notice.value.text = ''; }, 4200);
}

async function run<R extends EngineRequest>(request: R) {
  busy.value = true;
  try {
    return await api.engine(request);
  } finally {
    busy.value = false;
  }
}

function clearQuick() {
  clicked.value = null;
  selection.value = null;
  window.getSelection()?.removeAllRanges();
  reader.value?.clearHighlight();
}
function adopt(result: Workspace, reset = false) {
  if (reset) {
    draft.value = null;
    rangeFor.value = null;
  }
  if (reset || material.value?.id !== result.current?.id) {
    clearQuick();
    selected.value = null;
    issues.value = [];
  }
  workspace.value = result;
}

function adoptProject(result: Workspace) {
  reviewCategory.value = 'all';
  adopt(result, true);
}

onMounted(async () => {
  try {
    const [project, { settings }] = await Promise.all([api.initialProject(), api.preferences()]);
    if (!viewOptions.value) applyPreferences(settings, false);
    if (project && 'view' in project) adoptProject(project.view);
    else if (project && 'locked' in project) await projectDialogs.value?.unlock(project.title);
    else if (project) announce(project.warning, true);
  } catch (error) {
    announce(prettyError(error), true);
  } finally {
    busy.value = false;
  }
});

async function reveal(id: number | null) {
  selected.value = id;
  await nextTick();
  await reader.value?.reveal(id);
  await review.value?.reveal();
}

async function openMaterial(id: string) {
  if (busy.value) return false;
  if (id !== material.value?.id) {
    if (sourceDirty.value && !await confirmSourceDiscard('switch')) return false;
    openingMaterial.value = true;
    try {
      const result = await run({ op: 'open', materialId: id });
      endSourceEdit();
      adopt({...workspace.value, current: result.current});
      rangeFor.value = null;
      announce();
    } catch (error) {
      announce(prettyError(error), true);
      return false;
    } finally {
      openingMaterial.value = false;
    }
  }
  return true;
}

async function selectMaterial(id: string) {
  if (await openMaterial(id)) mode.value = 'redact';
}

function moveWorkspaceTab(event: KeyboardEvent) {
  let next: WorkspaceMode;
  switch (event.key) {
    case 'ArrowLeft':
    case 'ArrowRight': next = mode.value === 'redact' ? 'restore' : 'redact'; break;
    case 'Home': next = 'redact'; break;
    case 'End': next = 'restore'; break;
    default: return;
  }
  event.preventDefault();
  mode.value = next;
  document.getElementById(`${next}-tab`)?.focus();
}

async function jump(row: Pick<Occurrence, 'materialId' | 'itemId' | 'start' | 'end'>, focusSource = false) {
  if (sourceEdit.value?.id === row.materialId) {
    mode.value = 'redact';
    announce('请先应用或取消原文修改，再定位到原文。', true);
    return;
  }
  if (!await openMaterial(row.materialId)) return;
  mode.value = 'redact';
  rangeFor.value = null;
  clearQuick();
  if (row.itemId !== null) await reveal(row.itemId);
  else {
    await reveal(null);
    if (focusSource) await reader.value?.highlightSpan(row);
    else await reader.value?.selectSpan(row);
  }
}

async function locate(issue: Issue) {
  const id = issue.materialId || material.value?.id;
  if (!id || !await openMaterial(id)) return;
  if (issue.itemId !== undefined) {
    clicked.value = issue.itemId;
    await reveal(issue.itemId);
    reader.value?.anchorItem(issue.itemId);
  } else if (issue.start !== undefined && issue.end !== undefined) {
    await reader.value?.selectSpan({ start: issue.start, end: issue.end });
  }
}

async function toggleSidebar() {
  try {
    const { settings } = await api.changePreferences({ sidebarCollapsed: !collapsed.value });
    collapsed.value = settings.usage.sidebarCollapsed;
  } catch (error) { announce(prettyError(error), true); }
}

async function changeMappingScope(scope: MappingScope, remember: boolean) {
  try {
    const saved = remember ? await api.changePreferences({ mappingScope: scope }) : null;
    mappingScope.value = saved?.settings.usage.mappingScope ?? scope;
  } catch (error) { announce(prettyError(error), true); }
}

function openSettings(section?: SettingsSection) {
  void api.openSettings(section).catch(error => announce(prettyError(error), true));
}

onUnmounted(api.onInferenceUnavailable(async () => {
  if (await unavailableDeviceDialog.value?.ask({ title: '所选推理设备不可用', accept: '重新选择', cancel: '稍后' })) {
    openSettings('inference');
  }
}));

async function manageMaterial(action: typeof materialEdit.action, id: string) {
  const item = workspace.value.documents.find(doc => doc.id === id);
  if (!item || busy.value) return;
  Object.assign(materialEdit, {action, id, title:item.title, error:''});
  materialDialog.value?.showModal();
}

async function applyMaterial() {
  const { action, id, title } = materialEdit;
  if (busy.value || !id) return;
  materialEdit.error = '';
  try {
    const result = action === 'rename' ? await run({op:'renameMaterial', materialId:id, title})
      : await run({op:'deleteMaterial', materialId:id});
    adopt(result.view, action !== 'rename');
    if (action !== 'rename') { draft.value = null; rangeFor.value = null; }
    if (action === 'delete') {
      if (sourceEdit.value?.id === id) endSourceEdit();
      removeFromQueue(id);
    }
    materialDialog.value?.close();
  } catch (error) {
    materialEdit.error = prettyError(error);
  }
}

function findProject(text: string) {
  return api.engine({ op: 'findOriginal', text });
}
async function addMaterial() {
  if (busy.value || importEncodingTitle.value || !input.text.trim()) return;
  if (sourceDirty.value && !await confirmSourceDiscard('add')) return;
  try {
    const result = await run({ op: 'add', text: input.text, title: input.title, sourcePath: input.path ?? undefined });
    endSourceEdit();
    adopt(result.view, true);
    mode.value = 'redact';
    importDialog.value?.close();
  } catch (error) {
    importError.value = prettyError(error);
    return;
  }
  identify();
}

function fromDocument(id: number) {
  if (!ready.value || busy.value || sourceEdit.value) return;
  clicked.value = id;
  const groupId = material.value?.items.find(row => row.id === id)?.group;
  if (groupId) review.value?.selectGroup(groupId);
  void reveal(id);
}
function trackSelection(span: Span | null) {
  selection.value = span;
  if (span) clicked.value = null;
}

async function getSelection(): Promise<Occurrence | null> {
  if (!material.value) return null;
  const span = selection.value || quickItem.value || selectedItem.value;
  if (!span) return null;
  return run({ op: 'candidate', materialId: material.value.id, start: span.start, end: span.end });
}
async function fromSelection(mode: 'create' | 'bind') {
  if (busy.value) return;
  const first = await getSelection().catch(error => { announce(prettyError(error), true); return null; });
  if (!first) return;
  const kind = material.value?.items.find(row => row.id === first.itemId)?.type || overlap.value[0]?.type;
  const active = makeDraft(mode, { title: mode === 'create' ? '新建映射' : '并入已有映射',
    type: kind || 'person', query: first.original, targetOriginal: first.original });
  register(active, [first], true);
  clearQuick();
}
async function addSelection() {
  const active = draft.value;
  if (!active || busy.value) return;
  try {
    const row = await getSelection();
    if (!row) return;
    register(active, [row], true);
    active.error = '';
    clearQuick();
  } catch (error) {
    active.error = prettyError(error);
  }
}
async function searchDraft() {
  const active = draft.value;
  if (!active || busy.value || !active.query.trim()) return;
  active.error = '';
  try {
    const rows = await run({ op: 'search', text: active.query,
      materialId: active.scope === 'current' ? material.value?.id : null });
    active.rows = active.rows.filter(row => active.chosen.has(positionKey(row)));
    active.searchKeys = new Set(rows.map(positionKey));
    active.searched = true;
    register(active, rows);
    if (!rows.length && active.rows.length) active.error = '当前搜索范围没有同文位置。';
  } catch (error) {
    active.error = prettyError(error);
  }
}
async function startRange() {
  if (!material.value || rangeTarget.value === undefined || overlap.value.length > 1) return;
  const id = rangeTarget.value;
  if (!selection.value) {
    rangeFor.value = { materialId: material.value.id, id };
    clicked.value = null;
    return;
  }
  await finishRange(id);
}
async function chooseRange(row: Occurrence) {
  if (row.itemId === null || !await openMaterial(row.materialId)) return;
  clearQuick();
  rangeFor.value = { materialId: row.materialId, id: row.itemId };
  await reveal(row.itemId);
}
async function finishRange(id = rangeFor.value?.id) {
  const doc = material.value;
  const span = selection.value;
  const row = doc?.items.find(item => item.id === id);
  if (!doc || !span || !row || busy.value || (rangeFor.value && rangeFor.value.materialId !== doc.id)) return;
  const mapping = workspace.value.groups.find(group => group.id === row.group);
  // Keep the original item identity so the engine replaces its range in place.
  const ix = originalIndex.value;
  const original = ix.slice(span.start, span.end);
  if (!original.trim()) return;
  const entry: Occurrence = { ...span, materialId: doc.id, title: doc.title, line: ix.lines[span.start]!,
    itemId: row.id, original, before: '', after: '', replacement: row.replacement,
    group: row.group, action: row.action };
  if (mapping) {
    const old = mapping.occurrences.find(item => item.materialId === doc.id && item.itemId === row.id);
    if (!old) return;
    const editing = draft.value?.mode === 'edit' && draft.value.groupId === mapping.id;
    const key = positionKey(old);
    if (!editing) {
      if (positionKey(entry) === key) { rangeFor.value = null; clearQuick(); return; }
      const siblings = mapping.occurrences.filter(item => item.original === old.original);
      const sync = siblings.length > 1 && await syncRangeDialog.value?.ask({
        title: '也修正其他同词位置？', accept: '查看其他位置', cancel: '只改这处', focusCancel: true,
      });
      if (!sync && await applyCompact({mode:'editMapping', groupId:mapping.id, code:mapping.code, positions:[entry]})) return;
      const active = editMapping(mapping, sync ? undefined : old, siblings, old.original);
      setOriginal(original);
      active.originalEdit!.manual[key] = entry;
      active.edits[key] = entry;
    } else {
      const active = draft.value!;
      setOriginal(original);
      if (positionKey(entry) !== key) {
        active.originalEdit!.manual[key] = entry;
        active.edits[key] = entry;
      } else {
        delete active.originalEdit!.manual[key];
        delete active.edits[key];
      }
    }
  } else {
    const active = makeDraft('create', { title: '重选原文位置', type: row.type, query: original });
    register(active, [entry], true);
  }
  rangeFor.value = null;
  clearQuick();
  if (mapping) await reader.value?.highlightSpan(span);
}
async function keepSelection() {
  if (busy.value) return;
  const row = await getSelection().catch(error => { announce(prettyError(error), true); return null; });
  if (row) await keepPosition(row);
}

async function applyCompact(change: Change) {
  try {
    const result = await run({op:'previewAdjustment', change:changePayload(change)});
    return 'preview' in result && result.preview.compact &&
      await commit(change, undefined, result.preview.revision);
  } catch (error) {
    announce(prettyError(error), true);
    return false;
  }
}

async function keepPosition(row: Occurrence) {
  if (await applyCompact({mode:'keep', positions:[row]})) return;
  const active = makeDraft('remove', {title:'不脱敏', groupId:row.group ?? '', keep:true});
  register(active, [row], true);
  clearQuick();
}

async function commit(change: Change, report = (message: string, _issue?: Issue) => announce(message, true), expectedRevision?: number) {
  if (busy.value) return false;
  try {
    const result = await run({ op: 'apply', change: changePayload(change), expectedRevision });
    if ('issue' in result) {
      report(result.issue.message, result.issue);
      return false;
    }
    adopt(result.view);
    issues.value = [];
    rangeFor.value = null;
    clearQuick();
    if (result.focus && result.focus.materialId === material.value?.id) await reveal(result.focus.itemId);
    announce('已应用订正');
    return true;
  } catch (error) {
    report(prettyError(error));
    return false;
  }
}
async function applyDraft() {
  const active = draft.value;
  const change = draftChange.value;
  const shown = visibleImpact.value;
  if (!active || !change || rangeFor.value || !shown || !('preview' in shown) ||
    !recoveryChoicesComplete(shown.preview.sources, active.primaries)) return;
  active.issue = null;
  active.error = '';
  const result = await commit(change, (message, issue) => { active.error = message; active.issue = issue || null; },
    shown && 'preview' in shown ? shown.preview.revision : undefined);
  if (result) {
    const destination = change.resolution?.targetId || change.targetId || active.groupId;
    draft.value = null;
    if (active.mode === 'merge') groupDialog.value?.close();
    if (workspace.value.groups.some(item => item.id === destination)) await review.value?.showGroup(destination);
  }
  else if (draft.value?.issue?.stalePreview) {
    const current = await run({ op: 'view' }).catch(() => null);
    if (current) adopt(current.view);
  }
}
function addAlias(item: Group) {
  clearQuick();
  makeDraft('bind', {title:'归并其他词', groupId:item.id, fixedTarget:true});
}

function editMapping(item: Group, origin?: Occurrence, rows = item.occurrences, word = item.primary, supplement?: Adjustment['supplement']) {
  const value = origin?.original ?? word;
  clearQuick();
  return makeDraft('edit', {title: supplement ? '补找未脱敏位置' : '编辑映射', groupId:item.id, rows,
    type:item.type, code:item.code.slice(1, -1), supplement,
    originalEdit: { base: value, value, origin, manual: {}, chosenByUser: new Set() } });
}

function openGroupAction(action: 'edit' | 'supplement' | 'merge' | 'delete', item: Group) {
  if (openingMaterial.value) return;
  clearQuick();
  if (action === 'edit' || action === 'supplement') {
    editMapping(item, undefined, item.occurrences, item.primary, action === 'supplement' ? 'group' : undefined);
    return;
  }
  groupDialogId.value = item.id;
  groupAction.value = action;
  groupError.value = '';
  if (action === 'merge') makeDraft('merge', {title:'合并映射', groupId:item.id, rows:item.occurrences});
  void nextTick(() => groupDialog.value?.showModal());
}
function termAction(action: 'rebind' | 'remove' | 'edit' | 'primary' | 'supplement', item: Group, word: string, rows: Occurrence[]) {
  clearQuick();
  if (action === 'primary') {
    makeDraft('primary', {title:'设为恢复原词', groupId:item.id, recoveryOriginal:word});
    return;
  }
  if (action === 'edit' || action === 'supplement') {
    editMapping(item, undefined, rows, word, action === 'supplement' ? 'word' : undefined);
    return;
  }
  const searchKeys = new Set(rows.map(positionKey));
  const chosen = new Set(searchKeys);
  if (action === 'rebind') {
    makeDraft('bind', {title:'拆出或改绑', type:item.type, rows, searchKeys, chosen, rebindAlias:word, targetOriginal:word});
  } else {
    makeDraft('remove', {title:'取消此词脱敏', groupId:item.id, rows, searchKeys, chosen});
  }
}
function splitPositions() {
  const active = draft.value;
  if (!active?.rebindAlias || !picked.value.length) return;
  const rows = picked.value;
  makeDraft('create', {title:'新建映射', type:active.type, rows, chosen:new Set(rows.map(positionKey))});
}
async function positionAction(action: 'range' | 'bind' | 'keep', row: Occurrence) {
  if (busy.value) return;
  if (action === 'range') return chooseRange(row);
  if (action === 'keep') return keepPosition(row);
  const source = workspace.value.groups.find(item => item.id === row.group);
  const active = makeDraft('bind', {title:'换映射', type:source?.type || 'person',
    ...(source ? {rebindAlias:row.original} : {}), targetOriginal:row.original});
  register(active, [row], true);
  clearQuick();
}
function editQuickMapping() {
  const item = workspace.value.groups.find(group => group.id === quickItem.value?.group);
  if (item) editMapping(item);
}
async function applyGroup(keep = false) {
  if (!group.value) return;
  groupError.value = '';
  const change: Change = {mode:'delete', groupId:group.value.id, keep};
  if (await commit(change, message => { groupError.value = message; }, workspace.value.revision)) groupDialog.value?.close();
}

function closeGroupDialog() {
  if (draft.value?.mode === 'merge') draft.value = null;
  groupDialog.value?.close();
}

async function undo() {
  if (busy.value) return;
  try {
    const result = await run({ op: 'undo' });
    adopt(result.view, true);
    announce('已撤销上次订正', false, true);
  } catch (error) {
    announce(prettyError(error), true);
  }
}
async function output(kind: 'copy' | 'file') {
  if (!material.value || !canOutput.value) return;
  const id = material.value.id;
  busy.value = true;
  try {
    const result = await api.engine({ op: 'output', materialId: id });
    issues.value = 'issues' in result ? result.issues.map(issue => ({ ...issue, materialId: id })) : [];
    if ('issues' in result) {
      if (draft.value) announce('当前材料还有待处理的位置，请先完成调整。', true);
    } else if (kind === 'copy') {
      await api.copy(result.output);
      announce('已复制到剪贴板', false, true);
    } else {
      const path = await api.save(result.output, result.sourcePaths, result.filename);
      if (path) {
        const saved = await api.engine({ op: 'markExported', materialId: id, text: result.output });
        adopt(saved.view);
        announce('已导出 TXT', false, true);
      }
    }
  } catch (error) {
    announce(prettyError(error), true);
  } finally {
    busy.value = false;
  }
}
function showEvidence(link: Evidence) {
  clicked.value = null;
  return reader.value?.selectSpan({ start: link.statement_start ?? link.start, end: link.statement_end ?? link.end });
}
</script>

<template>
  <div class="desktop-body">
    <MaterialSidebar :documents="workspace.documents" :current="material?.id" :collapsed="collapsed" :locked="busy" :scanning="scanning"
      :queued="queued" :phases="scanPhases" :errors="scanErrors" :revision="workspace.revision" :find-project="findProject"
      @toggle="toggleSidebar" @add="showImport" @open="selectMaterial" @locate="jump($event, true)"
      @manage="manageMaterial" @settings="openSettings" />
    <main class="workspace">
      <div class="workspace-header">
        <div class="workspace-tabs" role="tablist" aria-label="工作区" @keydown="moveWorkspaceTab">
          <button v-for="tab in workspaceTabs" :id="`${tab.id}-tab`" :key="tab.id" type="button" role="tab"
            :aria-selected="mode === tab.id" :aria-controls="`${tab.id}-panel`" :tabindex="mode === tab.id ? 0 : -1"
            @click="mode = tab.id">{{ tab.label }}</button>
        </div>
        <button v-if="updateVersion" class="button small quiet workspace-update" @click="openSettings('updates')">
          发现新版 {{ updateVersion }}
        </button>
      </div>
      <section v-show="mode === 'redact'" id="redact-panel" class="workspace-main" role="tabpanel" aria-labelledby="redact-tab">
        <div v-if="notice.text || (material && (!ready || scanning === material.id))" class="notice"
          :class="{ error: notice.error || !!scanErrors[material?.id || ''] }" role="status">
          <span>{{ material && (scanPhases[material.id] || scanErrors[material.id] || (queued.includes(material.id) ? '排队中' : '')) ||
            notice.text || '当前材料尚未识别' }}</span>
          <button v-if="scanning === material?.id" class="button small" @click="cancelScan">取消识别</button>
          <button v-else-if="material && !ready && !queued.includes(material.id) && !sourceEdit" class="button small" :disabled="busy" @click="identify()">重新识别</button>
          <button v-else-if="notice.text === '已应用订正' && workspace.canUndo" class="button small" :disabled="busy" @click="undo">撤销</button>
        </div>
        <div v-if="rangeFor" class="notice">
          <span>请在原文中选出要替换的完整文字。</span>
          <div class="toolbar">
            <button class="button small" :disabled="!selection || busy" @mousedown.prevent @click="finishRange()">使用所选文字</button>
            <button class="button small quiet" @click="rangeFor = null; clearQuick()">取消</button>
          </div>
        </div>
        <div class="workbench" :class="{ 'workbench-empty': !showReview }">
          <div v-if="!material" class="empty-workspace">
            <img src="/legal-redactor-icon.png" width="58" height="58" alt="">
            <div class="empty-workspace-copy">
              <h2>法律文档脱敏</h2>
              <p>导入 Word（.docx）、TXT 文件，或粘贴文本。</p>
            </div>
            <div class="toolbar">
              <button class="button primary" :disabled="busy" @click="showImport">添加文本材料</button>
              <button class="button" :disabled="busy || projectBusy" @click="projectDialogs?.projectAction('open')">打开项目</button>
            </div>
          </div>
          <DocumentReader v-else ref="reader" :address="material.id" :material="material" :selected="selected"
            :view-options="viewOptions"
            :can-output="canOutput" :active="mode === 'redact'"
            :edit-text="sourceEdit?.text" :revising="revising" :edit-error="sourceError"
            :edit-disabled="busy || scanning === material.id || queued.includes(material.id) || !!draft || !!rangeFor"
            :apply-disabled="busy || !!scanning || !sourceDirty || !sourceEdit?.text.trim()"
            :show-quick="!!readySelection && !rangeFor && !busy && !sourceEdit && (!draft ||
              (draft.mode === 'create' || draft.mode === 'bind') && !draft.rebindAlias)"
            @select="fromDocument" @selection="trackSelection" @output="output" @dismiss="clearQuick"
            @edit="beginSourceEdit" @update:edit-text="sourceEdit && (sourceEdit.text = $event)"
            @cancel-edit="endSourceEdit" @apply-edit="applySourceEdit">
            <template #quick>
              <template v-if="draft && ['create','bind'].includes(draft.mode)">
                <button class="button small primary" @mousedown.prevent @click="addSelection">加入所选位置</button>
              </template>
              <template v-else-if="selection && overlap.length === 1">
                <button class="button small primary quick-range" @mousedown.prevent @click="startRange">
                  {{ overlap[0]?.group ? `将『${overlap[0].original}』改为『${selectedText}』` : '重选原文' }}
                </button>
              </template>
              <template v-else-if="selection && !overlap.length">
                <button class="button small" @mousedown.prevent @click="fromSelection('create')">新建映射</button>
                <button class="button small" @mousedown.prevent @click="fromSelection('bind')">并入已有映射</button>
              </template>
              <template v-else-if="quickItem">
                <button class="button small" @mousedown.prevent @click="startRange">改这处</button>
                <button v-if="quickItem.group" class="button small" @mousedown.prevent @click="editQuickMapping">改映射</button>
                <template v-else>
                  <button class="button small" @mousedown.prevent @click="fromSelection('create')">新建映射</button>
                  <button class="button small" @mousedown.prevent @click="fromSelection('bind')">并入已有映射</button>
                </template>
                <button class="button small quiet" @mousedown.prevent @click="keepSelection">保留原文</button>
                <button v-if="evidence" class="button small quiet" @mousedown.prevent @click="showEvidence(evidence)">查看依据</button>
              </template>
              <button class="button small quiet icon-button" aria-label="关闭快捷操作" @mousedown.prevent @click="clearQuick">×</button>
            </template>
          </DocumentReader>
          <AdjustmentPanel v-if="draft && draft.mode !== 'merge'" :key="draftKey" :draft="draft" :groups="workspace.groups" :material-id="material?.id"
            :selected="selected" :locked="busy" :previewing="previewing" :impact="visibleImpact"
            :preview-sources="previewSources" :target-code-choices="targetCodeChoices"
            :merge-prompt="mergePrompt" :range-for="rangeFor"
            :suggestions="visibleSuggestions" :additions="availableAdditions" :same-word-groups="sameWordGroups"
            :same-word-target="sameWordTarget" :edit-target-id="draftChange?.resolution?.targetId" @original="setOriginal"
            @cancel="draft = null; rangeFor = null; clearQuick()" @search="searchDraft" @jump="jump($event, true)" @reselect="chooseRange"
            @issue="locate" @apply="applyDraft" @split="splitPositions" />
          <ReviewPanel v-if="showReview" v-show="!draft || draft.mode === 'merge'" ref="review" :material="material" :groups="workspace.groups" :pending="workspace.pending"
            :issues="issues" :selected="selected" :locked="(busy && !openingMaterial) || !!sourceEdit" :opening="openingMaterial" :can-undo="workspace.canUndo"
            v-model:category="reviewCategory" :scope="mappingScope" @scope="changeMappingScope" @jump="jump" @issue="locate"
            @create="makeDraft('create'); clearQuick()" @group="openGroupAction" @term="termAction"
            @add-term="addAlias" @position-action="positionAction" @undo="undo" />
        </div>
      </section>
      <RestoreWorkspace v-show="mode === 'restore'" id="restore-panel" role="tabpanel" aria-labelledby="restore-tab"
        :groups="workspace.groups" :notice="notice" :view-options="viewOptions" :active="mode === 'restore'" @notice="announce" />
    </main>
  </div>

  <DecisionDialog ref="discardSourceDialog" />
  <DecisionDialog ref="unavailableDeviceDialog" />
  <DecisionDialog ref="syncRangeDialog" />
  <ProjectDialogs ref="projectDialogs" :busy="busy" :source-dirty="sourceDirty" :is-import-open="() => !!importDialog?.open"
    @busy="busy = $event" @redact="mode = 'redact'" @adopt="adoptProject" @notice="announce" />

  <dialog ref="importDialog" class="import-dialog" aria-labelledby="import-title" @cancel.prevent="cancelImport" @close="clearImport">
    <form class="dialog-form" @submit.prevent="addMaterial">
      <div class="dialog-heading">
        <h2 id="import-title">添加文本材料</h2>
        <button type="button" class="button quiet small close-dialog" aria-label="关闭" :disabled="busy" @click="importDialog?.close()">×</button>
      </div>
      <div class="import-content">
        <div class="import-source">
          <span v-if="importFilename" class="import-filename" :title="importFilename">{{ importFilename }}</span>
          <label v-else for="import-text">原文</label>
          <div class="toolbar">
            <button v-if="input.path" type="button" class="button small quiet" :disabled="busy" @click="pasteInstead">改用粘贴</button>
            <button type="button" class="button small" :disabled="busy" @click="pickFile">
              {{ openingImport && !extractingWord ? '正在打开…' : input.path ? '更换文件' : '打开文件' }}
            </button>
          </div>
        </div>
        <div v-if="importEncodingTitle" class="import-encoding" aria-live="polite">
          <span>「{{ importEncodingTitle }}」需要选择编码</span>
          <div class="toolbar">
            <button type="button" class="button small" :disabled="busy" @click="readSimplifiedChinese">简体中文（GB18030）</button>
            <button v-if="!input.path" type="button" class="button small quiet" :disabled="busy" @click="pasteInstead">改用粘贴</button>
          </div>
        </div>
        <div class="import-text-area">
          <textarea id="import-text" ref="inputText" v-model="previewText" :disabled="busy" :readonly="!!input.path"
            :aria-label="input.path ? '正文预览' : undefined" placeholder="粘贴或输入文本"></textarea>
          <div v-if="extractingWord" class="import-progress" role="status">
            <span aria-hidden="true"></span>正在提取正文…
          </div>
        </div>
        <p v-if="importPreview" class="import-preview-note">正文共 {{ importPreview.count.toLocaleString('zh-CN') }} 字，当前显示开头节选。</p>
        <p v-if="importError" class="form-error" role="alert">{{ importError }}</p>
      </div>
      <label class="import-name">材料名称<input v-model="input.title" :disabled="busy" placeholder="留空自动命名"></label>
      <div class="dialog-actions">
        <button type="button" class="button" :disabled="busy && !extractingWord" @click="cancelImport">
          {{ extractingWord ? '取消提取' : '取消' }}
        </button>
        <button class="button primary" :disabled="busy || !!importEncodingTitle || !input.text.trim()">添加并识别</button>
      </div>
    </form>
  </dialog>

  <dialog ref="materialDialog" aria-labelledby="material-title" @cancel.prevent="!busy && materialDialog?.close()">
    <form class="dialog-form" @submit.prevent="applyMaterial">
      <div class="dialog-heading"><h2 id="material-title">{{ materialEdit.action === 'rename' ? '重命名材料' : '移除材料' }}</h2></div>
      <label v-if="materialEdit.action === 'rename'">材料名称<input v-model="materialEdit.title" :disabled="busy" autofocus></label>
      <template v-else>
        <p v-if="sourceDirty && sourceEdit?.id === materialEdit.id">放弃未应用的修改并移除「{{ materialEdit.title }}」？</p>
        <p v-else>从项目中移除「{{ materialEdit.title }}」？</p>
      </template>
      <p v-if="materialEdit.error" class="form-error" role="alert">{{ materialEdit.error }}</p>
      <div class="dialog-actions">
        <button type="button" class="button" :disabled="busy" @click="materialDialog?.close()">取消</button>
        <button class="button primary" :disabled="busy || (materialEdit.action === 'rename' && !materialEdit.title.trim())">
          {{ materialEdit.action === 'rename' ? '保存名称' : '确认移除' }}
        </button>
      </div>
    </form>
  </dialog>

  <dialog ref="groupDialog" :class="{'merge-dialog': groupAction === 'merge'}"
    :aria-label="groupAction === 'merge' ? '合并映射' : '取消脱敏'" @cancel.prevent="!busy && closeGroupDialog()">
    <AdjustmentPanel v-if="group && groupAction === 'merge' && draft?.mode === 'merge'" :key="draftKey"
      :draft="draft" :groups="workspace.groups" :material-id="material?.id" :selected="selected" :locked="busy"
      :previewing="previewing" :impact="visibleImpact" :preview-sources="previewSources" :target-code-choices="targetCodeChoices"
      :merge-prompt="null" :range-for="null" :suggestions="null" @apply="applyDraft" @cancel="closeGroupDialog"
      @jump="jump($event, true)" @issue="locate">
      <template #merge-target>
        <div class="merge-target">
          <div class="group-preview"><strong>{{ group.primary }}</strong> → {{ group.code }}<span>{{ groupImpact }}</span></div>
          <MappingTargetPicker v-model="targetId" :groups="mergeTargets" :references="mergeReferences"
            :disabled="busy && !previewing" autofocus />
        </div>
      </template>
    </AdjustmentPanel>
    <form v-else-if="group && groupAction === 'delete'" class="dialog-form" @submit.prevent="applyGroup()">
      <div class="dialog-heading">
        <h2>取消脱敏</h2>
        <button type="button" class="button quiet small close-dialog" aria-label="关闭映射操作" :disabled="busy" @click="groupDialog?.close()">×</button>
      </div>
      <div class="group-preview"><strong>{{ group.primary }}</strong> → {{ group.code }}<span v-if="groupRows.length">{{ groupImpact }}</span></div>
      <p v-if="groupError" class="form-error" role="alert">{{ groupError }}</p>
      <div class="dialog-actions">
        <button type="button" class="button" :disabled="busy" @click="groupDialog?.close()">取消</button>
        <button v-if="groupRows.length" type="button" class="button" :disabled="busy" @click="applyGroup(true)">保留原文</button>
        <button class="button primary" :disabled="busy">
          {{ groupRows.length ? '标为待核' : '确认' }}
        </button>
      </div>
    </form>
  </dialog>
</template>

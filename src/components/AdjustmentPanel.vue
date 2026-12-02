<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import type { TargetCodeChoice } from '../../engine/workspace-types';
import MappingTargetPicker from './MappingTargetPicker.vue';
import RecoveryChoice from './RecoveryChoice.vue';
import { kindLabel, labels, positionKey, recoveryChoicesComplete, type Adjustment, type AdjustmentPreview, type AdjustmentPreviewResult, type Group, type Issue, type Occurrence,
  type RangeCandidate, type RangeSuggestion } from '../model';

const props = defineProps<{
  draft: Adjustment; groups: Group[]; materialId?: string; selected: number | null; locked: boolean;
  previewing: boolean; impact: AdjustmentPreviewResult | null; previewSources: AdjustmentPreview['sources'];
  targetCodeChoices: TargetCodeChoice[];
  mergePrompt: Issue | null; rangeFor: { materialId: string; id: number } | null;
  suggestions: { rows: RangeSuggestion[]; code: string; error?: string } | null;
  additions?: Occurrence[]; sameWordGroups?: Group[]; sameWordTarget?: Group; editTargetId?: string;
}>();
const emit = defineEmits<{
  cancel: []; search: []; apply: []; split: [];
  jump: [row: Pick<Occurrence, 'materialId' | 'itemId' | 'start' | 'end'>]; issue: [issue: Issue];
  reselect: [row: Occurrence]; original: [value: string];
}>();
const target = computed(() => props.groups.find(group => group.id === props.draft.groupId));
const preview = computed(() => props.impact && 'preview' in props.impact ? props.impact.preview : null);
const previewIssue = computed(() => props.impact && 'issue' in props.impact ? props.impact.issue : null);
const error = computed(() => (props.impact && 'error' in props.impact ? props.impact.error
  : previewIssue.value?.merge || previewIssue.value?.targetCodeChoices ? '' : previewIssue.value?.message) || props.draft.error);
const editingLocked = computed(() => props.locked && !props.previewing);
const selectedRows = computed(() => props.draft.rows.filter(row => props.draft.chosen.has(positionKey(row))));
const selecting = computed(() => ['create', 'bind'].includes(props.draft.mode));
const canSearch = computed(() => selecting.value && !props.draft.rebindAlias);
const targetReferences = computed(() => props.draft.targetOriginal ? [props.draft.targetOriginal] : []);
const targetGroups = computed(() => {
  const source = props.draft.rebindAlias && props.draft.rows[0]?.group;
  return source ? props.groups.filter(group => group.id !== source) : props.groups;
});
const visibleRows = computed(() => !selecting.value || !props.draft.searched ? props.draft.rows
  : props.draft.rows.filter(row => props.draft.searchKeys.has(positionKey(row)) || props.draft.chosen.has(positionKey(row))));
const candidateInput = ref<HTMLInputElement>();
const originalInput = ref<HTMLTextAreaElement>();
const codeInput = ref<HTMLInputElement>();
onMounted(() => (originalInput.value || codeInput.value ||
  (props.draft.mode !== 'bind' || props.draft.fixedTarget ? candidateInput.value : undefined))?.focus());
const located = ref('');
function locate(row: Occurrence) {
  located.value = positionKey(row);
  emit('jump', row);
}
const editing = computed(() => props.draft.mode === 'edit');
const merging = computed(() => props.draft.mode === 'merge');
const choosingPrimary = computed(() => props.draft.mode === 'primary');
const pickingSource = ref(false);
const originalWord = computed({
  get: () => props.draft.originalEdit?.value || '',
  set: value => { pickingSource.value = false; emit('original', value); },
});
const wordChanged = computed(() => originalWord.value !== props.draft.originalEdit?.base);
const suggestionDismissed = ref(false);
const adoptedCode = ref<{old: string; code: string}>();
const suggestedCode = computed(() => wordChanged.value && (editCount.value || props.suggestions?.rows.some(row => row.candidates.length))
  ? props.suggestions?.code : '');
const codeText = (code: string) => code.replace(/^【|】$/gu, '');
const showSuggestion = computed(() => !suggestionDismissed.value && suggestedCode.value &&
  codeText(suggestedCode.value) !== codeText(props.draft.code.trim()));
const appliedSuggestion = computed(() => adoptedCode.value?.code === props.draft.code ? adoptedCode.value : undefined);
function acceptCode() {
  if (!suggestedCode.value) return;
  adoptedCode.value = {old: props.draft.code, code: codeText(suggestedCode.value)};
  props.draft.code = adoptedCode.value.code;
}
function restoreCode() {
  if (!adoptedCode.value) return;
  props.draft.code = adoptedCode.value.old;
  adoptedCode.value = undefined;
}
const derivedCodes = computed(() => {
  const group = target.value;
  const code = codeText(props.draft.code.trim());
  if (!group || !code || code === codeText(group.code)) return [];
  return [...new Set(group.occurrences.filter(row => row.replacement !== group.code).map(row =>
    `【${code}${codeText(row.replacement).slice(codeText(group.code).length)}】`))];
});
const additionsDismissed = ref(false);
const additionsOpen = ref(false);
const additionScope = ref<'all' | 'current'>('all');
const showAdditions = computed(() => !additionsDismissed.value && !!props.additions?.length);
const additionWord = computed(() => {
  const words = new Set(props.additions?.map(row => row.original));
  return words.size === 1 ? words.values().next().value : '';
});
const scopedAdditions = computed(() => (props.additions ?? []).filter(row =>
  additionScope.value === 'all' || row.materialId === props.materialId));
const chosenAdditions = computed(() => new Set(props.draft.additions.map(positionKey)));
const allAdditionsChosen = computed(() => !!props.additions?.length && props.additions.every(row => chosenAdditions.value.has(positionKey(row))));
const scopedAdditionsChosen = computed(() => !!scopedAdditions.value.length && scopedAdditions.value.every(row =>
  chosenAdditions.value.has(positionKey(row))));
watch(() => props.additions, rows => {
  if (!props.suggestions || props.suggestions.error) return;
  const available = new Set(rows?.map(positionKey));
  props.draft.additions = props.draft.additions.filter(row => available.has(positionKey(row)));
});
watch(originalWord, () => {
  suggestionDismissed.value = false;
  adoptedCode.value = undefined;
  additionsDismissed.value = false;
  additionsOpen.value = false;
  additionScope.value = 'all';
});
function selectAdditions(rows: Occurrence[], checked: boolean) {
  const next = new Map(props.draft.additions.map(row => [positionKey(row), row]));
  for (const row of rows) {
    if (checked) next.set(positionKey(row), row);
    else next.delete(positionKey(row));
  }
  props.draft.additions = [...next.values()];
}
function dismissAdditions() {
  props.draft.additions = [];
  additionsDismissed.value = true;
}
const editCount = computed(() => Object.keys(props.draft.edits).length);
const conflict = computed(() => props.mergePrompt?.merge);
const conflictGroups = computed(() => props.groups.filter(group => conflict.value?.groups.includes(group.id)));
const needsConflictChoice = computed(() => conflict.value && (conflict.value.reason !== 'value' || !!previewIssue.value?.merge));
const mergeTarget = computed(() => props.groups.find(group =>
  group.id === (editing.value ? props.editTargetId : props.draft.resolution?.targetId)));
function occupiedCodes(group: Group) {
  return conflict.value?.occupants?.filter(item => item.groupId === group.id) ?? [];
}
function locateCode(group: Group, code?: string) {
  const row = code ? group.occurrences.find(row => row.replacement === code) : group.occurrences[0];
  if (row) locate(row);
}
function returnToCode() {
  props.draft.resolution = null;
  if (props.sameWordTarget) props.draft.sameWordChoice = 'retain';
  void nextTick(() => codeInput.value?.focus());
}
const mergeOptions = computed(() => new Map(conflict.value?.options.map(option => [option.groupId, option])));
const editRows = computed(() => {
  const edit = props.draft.originalEdit;
  if (!edit) return [];
  const suggestions = new Map(props.suggestions?.rows.map(row => [positionKey(row.original), row.candidates]));
  const rows = edit.origin ? [edit.origin] : props.draft.rows.filter(row => row.original === edit.base);
  return rows.map(row => {
    const key = positionKey(row);
    const manual = edit.manual[key];
    const candidates = suggestions.get(key) || [];
    const options = manual && !candidates.some(option => positionKey(option.position) === positionKey(manual))
      ? [{ position: manual, clear: false, overlap: false }, ...candidates] : candidates;
    return { key, row, options, selected: props.draft.edits[key] };
  });
});
const clearMatches = computed(() => editRows.value.filter(entry => entry.options.length === 1 && entry.options[0].clear));
const allClearSelected = computed(() => clearMatches.value.every(entry => entry.selected));
const resultCount = computed(() => props.draft.searchKeys.size);
const checkedResults = computed(() => [...props.draft.searchKeys].filter(key => props.draft.chosen.has(key)).length);
const allSelected = computed(() => resultCount.value > 0 && checkedResults.value === resultCount.value);
const affected = computed(() => preview.value?.materials || []);
const affectedCount = computed(() => affected.value.reduce((total, doc) => total + doc.changes.length, 0));
const removedCount = computed(() => affected.value.reduce((total, doc) => total + doc.removedCount, 0));
const restoredCount = computed(() => affected.value.reduce((total, doc) => total + doc.restoredCount, 0));
const destination = computed(() => {
  if (props.draft.mode === 'remove') return props.draft.keep ? '保留原文' : '转待核';
  if (merging.value && preview.value) {
    const count = preview.value.sources.find(source => source.id === props.draft.groupId)?.moved ?? 0;
    return `迁入 ${count} 处 → ${preview.value.code}`;
  }
  if (editing.value && preview.value) return `${preview.value.primary} → ${preview.value.code}`;
  return preview.value?.code || target.value?.code || '';
});
const canApply = computed(() => !props.locked && !props.rangeFor && preview.value !== null &&
  recoveryChoicesComplete(props.previewSources, props.draft.primaries));
const applyLabel = computed(() => {
  if (choosingPrimary.value) return '确认设置';
  if (props.draft.mode === 'remove') return `移出所选 ${selectedRows.value.length} 处`;
  if (merging.value || props.draft.resolution?.mode === 'whole') return '确认合并';
  if (props.draft.resolution?.mode === 'selected') return '确认改绑';
  if (props.draft.rebindAlias) return `改绑所选 ${selectedRows.value.length} 处`;
  if (!editing.value) return `应用到所选 ${selectedRows.value.length} 处`;
  return '保存';
});
const editSummary = computed(() => {
  if (!editing.value) return '';
  if (props.draft.resolution?.mode === 'whole') return `合并本组 ${props.draft.rows.length} 处${preview.value ? `至「${preview.value.primary}」` : ''}`;
  return [
    editCount.value ? `${mergeTarget.value ? `并入${mergeTarget.value.code}` : '改范围'} ${editCount.value} 处` : '',
    props.draft.additions.length ? `纳入 ${props.draft.additions.length} 处` : '',
    !mergeTarget.value && props.draft.code.trim() && codeText(props.draft.code.trim()) !== codeText(target.value?.code ?? '')
      ? `改用【${codeText(props.draft.code.trim())}】` : '',
  ].filter(Boolean).join(' · ');
});

function changeSelection(key: string, checked: boolean) {
  if (checked) props.draft.chosen.add(key);
  else props.draft.chosen.delete(key);
}
function toggle(row: Occurrence, event: Event) {
  changeSelection(positionKey(row), (event.target as HTMLInputElement).checked);
}
function toggleResults(event: Event) {
  const checked = (event.target as HTMLInputElement).checked;
  for (const key of props.draft.searchKeys) changeSelection(key, checked);
}

function toggleEdit(key: string, candidate: RangeCandidate, checked: boolean) {
  props.draft.originalEdit?.chosenByUser.add(key);
  if (checked) props.draft.edits[key] = candidate.position;
  else delete props.draft.edits[key];
}

function toggleClearMatches() {
  const checked = !allClearSelected.value;
  for (const entry of clearMatches.value) toggleEdit(entry.key, entry.options[0], checked);
}

function takeFrom(row?: Occurrence) {
  const target = row || (editRows.value.length === 1 ? editRows.value[0].row : undefined);
  pickingSource.value = !target;
  if (target) emit('reselect', target);
}

function resolve(mode: 'whole' | 'selected' | 'retain', targetId?: string) {
  const previous = props.draft.resolution;
  if (mode === 'retain' && props.sameWordTarget) props.draft.sameWordChoice = 'retain';
  props.draft.resolution = previous?.mode === mode && previous.targetId === targetId ? null : { mode, targetId };
}
</script>

<template>
  <section class="card review adjustment" :class="{ 'merge-preview': merging || choosingPrimary }" :aria-label="draft.title">
    <div class="review-heading">
      <h2>{{ draft.title }}</h2>
      <div class="toolbar">
        <button class="button small quiet" :disabled="locked" @click="emit('cancel')">取消</button>
      </div>
    </div>
    <slot v-if="merging" name="merge-target" />
    <div v-if="!merging && !choosingPrimary" class="adjust-controls">
      <template v-if="editing && target">
        <div class="edit-original-field">
          <label for="mapping-original">原词</label>
          <button v-if="editRows.length" type="button" class="button small quiet" :disabled="locked" @click="takeFrom()">从原文重选</button>
          <textarea id="mapping-original" ref="originalInput" v-model="originalWord" rows="1"
            :disabled="editingLocked || !editRows.length"></textarea>
        </div>
        <p v-if="draft.resolution?.targetId && mergeTarget" class="adjust-target">并入{{ mergeTarget.code }}</p>
        <fieldset v-else-if="sameWordTarget && !draft.resolution" v-show="previewIssue?.merge?.reason !== 'range'" class="same-word-choice">
          <legend>已有同词映射</legend>
          <label v-for="group in sameWordGroups" :key="group.id">
            <input type="radio" name="same-word-mapping" :checked="sameWordTarget?.id === group.id" :disabled="editingLocked"
              @change="draft.resolution = null; draft.sameWordChoice = group.id">
            <span>直接并入{{ group.code }}</span>
          </label>
          <label><input type="radio" name="same-word-mapping" :disabled="editingLocked"
            @change="draft.resolution = null; draft.sameWordChoice = 'retain'">作为独立映射保留</label>
        </fieldset>
        <template v-else>
          <div class="edit-field">
            <label for="mapping-code">代号</label>
            <span class="code-input">
              <span aria-hidden="true">【</span>
              <input id="mapping-code" ref="codeInput" v-model="draft.code" :disabled="editingLocked" maxlength="42"
                @input="adoptedCode = undefined">
              <span aria-hidden="true">】</span>
            </span>
          </div>
          <div v-if="appliedSuggestion || showSuggestion" class="edit-suggestion">
            <span>{{ appliedSuggestion ? `已改用【${appliedSuggestion.code}】` : '按新原词建议' }}</span>
            <button v-if="appliedSuggestion" type="button" class="button small quiet" :disabled="editingLocked" @click="restoreCode">
              还原【{{ codeText(appliedSuggestion.old) }}】
            </button>
            <button v-else type="button" class="button small quiet" :disabled="editingLocked" @click="acceptCode">改用{{ suggestedCode }}</button>
            <button v-if="!appliedSuggestion" type="button" class="button small quiet icon-button" aria-label="关闭代号建议"
              :disabled="editingLocked" @click="suggestionDismissed = true">×</button>
          </div>
          <p v-if="derivedCodes.length" class="edit-derived">衍生代号同步改为{{ derivedCodes.join('、') }}</p>
          <button v-if="draft.sameWordChoice === 'retain'" class="button small quiet return-to-merge" type="button"
            :disabled="editingLocked" @click="draft.sameWordChoice = ''">改为并入已有映射</button>
        </template>
      </template>
      <div v-if="draft.mode === 'create'" class="adjust-fields">
        <label>类别<select v-model="draft.type" aria-label="类别" :disabled="editingLocked"><option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option></select></label>
        <label>代号<input ref="codeInput" v-model="draft.code" :disabled="editingLocked" :placeholder="preview?.code || '自动分配'"></label>
      </div>
      <p v-if="draft.fixedTarget && target" class="adjust-target">
        {{ target.primary }} → {{ target.code }}
      </p>
      <MappingTargetPicker v-if="draft.mode === 'bind' && !draft.fixedTarget" v-model="draft.groupId"
        :groups="targetGroups" :references="targetReferences" :disabled="editingLocked" autofocus />
      <button v-if="draft.title === '拆出或改绑'" class="button small quiet return-to-merge" :disabled="locked || !selectedRows.length"
        @click="emit('split')">拆出为新映射</button>
      <form v-if="canSearch" class="candidate-search" @submit.prevent="emit('search')">
        <input ref="candidateInput" v-model="draft.query" type="search" aria-label="查找同文位置" placeholder="输入原词找位置">
        <select v-model="draft.scope" aria-label="候选材料范围">
          <option value="all">全部材料</option><option value="current">本份材料</option>
        </select>
        <button class="button small" :disabled="locked || !draft.query.trim()">查找</button>
      </form>
      <div v-if="draft.mode === 'remove'" class="disposition" aria-label="移出后处理">
        <label><input v-model="draft.keep" type="radio" :value="false">转待核</label>
        <label><input v-model="draft.keep" type="radio" :value="true">保留原文</label>
      </div>
    </div>
    <div v-if="!editing && resultCount" class="candidate-batch">
      <label>
        <input type="checkbox" :checked="allSelected" :disabled="editingLocked"
          :indeterminate="checkedResults > 0 && !allSelected" aria-label="全选本次结果" @change="toggleResults">
        <span>{{ allSelected ? '取消全选' : '全选本次结果' }}</span>
      </label>
      <span>{{ checkedResults }} / {{ resultCount }} 处</span>
    </div>
    <div v-if="editing" class="adjust-results">
      <div v-if="editRows.length && (wordChanged || pickingSource)" class="edit-position-heading">原有位置 <span>{{ editCount }} / {{ editRows.length }} 处</span></div>
      <p v-if="pickingSource" class="edit-position-status" role="status">选择要取词的那一处。</p>
      <p v-if="wordChanged && !originalWord.trim()" class="edit-position-status">请输入原词。</p>
      <p v-else-if="wordChanged && !suggestions" class="edit-position-status" role="status">正在匹配原文位置…</p>
      <p v-else-if="suggestions?.error" class="form-error" role="alert">{{ suggestions.error }}</p>
      <div v-if="clearMatches.length > 1" class="edit-batch">
        <button type="button" class="button small" :disabled="editingLocked" @click="toggleClearMatches">{{ allClearSelected ? '取消明确匹配' : '全选明确匹配' }}</button>
      </div>
      <div v-for="{ key, row, options, selected: replacement } in wordChanged || pickingSource ? editRows : []" :key="key" class="mapping-edit-row"
        :class="{ current: rangeFor?.materialId === row.materialId && rangeFor.id === row.itemId, checked: !!replacement }">
        <div class="mapping-edit-actions">
          <span class="occurrence-meta">{{ row.title }} · 第 {{ row.line }} 行</span>
          <button class="button small quiet candidate-locate" :disabled="locked"
            @click="replacement ? emit('jump', { ...replacement, itemId: null }) : locate(row)">定位原文</button>
        </div>
        <p class="snippet">{{ row.before }}<b>{{ row.original }}</b>{{ row.after }}</p>
        <div v-for="option in options" :key="positionKey(option.position)" class="edited-range">
          <label class="candidate-select edit-choice">
            <input type="checkbox" :disabled="editingLocked"
              :checked="!!replacement && positionKey(replacement) === positionKey(option.position)"
              @change="toggleEdit(key, option, ($event.target as HTMLInputElement).checked)">
            <span class="candidate-info">
              <span class="occurrence-meta">{{ row.original }} → {{ option.position.original }}<span v-if="option.overlap" class="warning"> · 覆盖其他标注</span></span>
              <span v-if="options.length > 1" class="snippet">{{ option.position.before }}<b>{{ option.position.original }}</b>{{ option.position.after }}</span>
            </span>
          </label>
          <button v-if="options.length > 1" class="button small quiet candidate-locate" :disabled="locked"
            @click="emit('jump', { ...option.position, itemId: null })">定位候选</button>
        </div>
        <div v-if="pickingSource || (wordChanged && suggestions && !options.length && !suggestions.error)" class="edited-range">
          <span v-if="wordChanged && suggestions && !options.length && !suggestions.error">本处未找到匹配</span>
          <button class="button small quiet" :disabled="locked" @click="takeFrom(row)">从这处取词</button>
        </div>
      </div>
      <section v-if="showAdditions && additions" class="edit-additions" aria-label="未脱敏同词">
        <div class="addition-heading">
          <button type="button" class="addition-title" :aria-expanded="additionsOpen" @click="additionsOpen = !additionsOpen">
            另有 {{ additions.length }} 处未脱敏<template v-if="additionWord">的「{{ additionWord }}」</template>
          </button>
          <button type="button" class="button small quiet icon-button" aria-label="关闭未脱敏同词" :disabled="editingLocked" @click="dismissAdditions">×</button>
        </div>
        <div class="addition-toolbar">
          <span>{{ chosenAdditions.size }} / {{ additions.length }} 处</span>
          <button type="button" class="button small" :disabled="editingLocked" @click="selectAdditions(additions, !allAdditionsChosen)">
            {{ allAdditionsChosen ? '取消全选' : '全部纳入' }}
          </button>
          <button type="button" class="button small quiet" :aria-expanded="additionsOpen" @click="additionsOpen = !additionsOpen">
            {{ additionsOpen ? '收起 ▴' : '查看 ▾' }}
          </button>
        </div>
        <template v-if="additionsOpen">
          <div class="addition-toolbar">
            <select v-model="additionScope" aria-label="未脱敏同词范围">
              <option value="current">本份材料</option><option value="all">全部材料</option>
            </select>
            <button v-if="scopedAdditions.length" type="button" class="button small quiet" :disabled="editingLocked"
              @click="selectAdditions(scopedAdditions, !scopedAdditionsChosen)">{{ scopedAdditionsChosen ? '取消本范围全选' : '全选本范围' }}</button>
          </div>
          <p v-if="!scopedAdditions.length" class="muted-empty">本份材料没有同词位置</p>
          <div v-for="row in scopedAdditions" :key="positionKey(row)" class="candidate-row"
            :class="{current: located === positionKey(row)}">
            <label class="candidate-select">
              <input type="checkbox" :checked="chosenAdditions.has(positionKey(row))" :disabled="editingLocked"
                @change="selectAdditions([row], ($event.target as HTMLInputElement).checked)">
              <span class="candidate-info">
                <span class="occurrence-meta">{{ row.title }} · 第 {{ row.line }} 行</span>
                <span class="snippet">{{ row.before }}<b>{{ row.original }}</b>{{ row.after }}</span>
              </span>
            </label>
            <button type="button" class="button small quiet candidate-locate" :disabled="locked"
              @click="locate(row)">定位 ↗</button>
          </div>
        </template>
      </section>
      <p v-else-if="draft.supplement && suggestions && !suggestions.error && !additionsDismissed && !additions?.length"
        class="muted-empty">没有未脱敏的同词</p>
    </div>
    <div v-else-if="!merging && !choosingPrimary" class="adjust-results">
      <p v-if="!visibleRows.length" class="muted-empty">{{ draft.searched ? '没有找到同文位置' : '在原文选词，或查找同文位置' }}</p>
      <div v-for="row in visibleRows" :key="positionKey(row)" class="candidate-row"
        :class="{ checked: draft.chosen.has(positionKey(row)), current: row.materialId === materialId && (located === positionKey(row) || (row.itemId !== null && row.itemId === selected)) }">
        <label class="candidate-select">
          <input type="checkbox" :aria-label="`选择${row.title}第 ${row.line} 行的${row.original}`"
            :disabled="editingLocked" :checked="draft.chosen.has(positionKey(row))" @change="toggle(row, $event)">
          <span class="candidate-info">
            <span class="occurrence-meta">{{ row.title }} · 第 {{ row.line }} 行
              <span v-if="selecting && draft.searched && !draft.searchKeys.has(positionKey(row))" class="candidate-origin"> · 已保留的选择</span>
              <span v-if="row.conflict" class="candidate-origin warning"> · {{ row.conflict }}</span>
              <span v-else-if="row.group" class="candidate-origin"> · {{ row.replacement }}</span>
              <span v-else-if="row.action === 'review'" class="candidate-origin warning"> · 待核</span>
            </span>
            <span class="snippet">{{ row.before }}<b>{{ row.original }}</b>{{ row.after }}</span>
          </span>
        </label>
        <button type="button" class="button small quiet candidate-locate"
          :disabled="locked" @click="locate(row)">定位原文 <span aria-hidden="true">↗</span></button>
      </div>
    </div>
    <div class="adjust-footer">
      <div class="adjust-impact-scroll">
        <div v-for="change in previewSources" :key="change.id" class="adjust-impact">
          <span v-if="change.moved">{{ change.primary }} {{ change.code }} · 移出 {{ change.moved }} 处{{ change.remaining ? '' : '，原组将移除' }}</span>
          <RecoveryChoice :source="change" :value="draft.primaries[change.id]" :locked="editingLocked"
            :show-code="!change.moved" @choose="draft.primaries[change.id] = $event" />
        </div>
        <label v-for="choice in targetCodeChoices" :key="choice.original" class="edit-field">
          <span>{{ choice.original }}的代号</span>
          <select :value="draft.targetCodes[choice.original] ?? ''" :aria-label="`${choice.original}的代号`" :disabled="editingLocked"
            @change="draft.targetCodes[choice.original] = ($event.target as HTMLSelectElement).value">
            <button type="button"><component :is="'selectedcontent'" /></button>
            <option value="" disabled>选择代号</option>
            <option v-for="{code, count} in choice.codes" :key="code" :value="code">{{ code }} · {{ count }} 处</option>
          </select>
        </label>
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
        <button v-if="previewIssue?.staleResolution" class="button small quiet" :disabled="editingLocked"
          @click="returnToCode">重新确认</button>
        <section v-if="needsConflictChoice" class="edit-conflicts" aria-label="映射冲突">
          <h3>映射冲突</h3>
          <p>{{ mergePrompt?.message }}</p>
          <div v-for="group in conflictGroups" :key="group.id" class="edit-conflict-target">
            <span><strong>{{ group.primary }} → {{ group.code }}</strong> · {{ kindLabel(group.type) }} · {{ group.occurrences.length }} 处</span>
            <div v-if="occupiedCodes(group).length" class="conflict-locations">
              <button v-for="item in occupiedCodes(group)" :key="item.code" class="button small quiet" :disabled="locked"
                @click="locateCode(group, item.code)">{{ item.kind === 'alias' ? '派生代号' : '主代号' }} {{ item.code }} · 定位原文</button>
            </div>
            <button v-else class="button small quiet" :disabled="locked" @click="locateCode(group)">定位冲突映射</button>
            <div class="toolbar">
              <button v-if="mergeOptions.get(group.id)?.whole" class="button small" :disabled="editingLocked"
                :aria-pressed="draft.resolution?.mode === 'whole' && draft.resolution.targetId === group.id"
                @click="resolve('whole', group.id)">合并整组</button>
              <button v-if="mergeOptions.get(group.id)?.selected && (editCount || selectedRows.length)" class="button small" :disabled="editingLocked"
                :aria-pressed="draft.resolution?.mode === 'selected' && draft.resolution.targetId === group.id"
                @click="resolve('selected', group.id)">{{ draft.mode === 'create' ? '绑定到已有映射' : '仅改绑所选位置' }}</button>
            </div>
          </div>
          <button v-if="conflict?.canRetain" class="button small" :disabled="editingLocked"
            :aria-pressed="draft.resolution?.mode === 'retain'" @click="resolve('retain')">保留本组，应用范围调整</button>
          <button v-if="conflict?.reason === 'code'" class="button small quiet" :disabled="editingLocked" @click="returnToCode">返回改代号</button>
        </section>
        <div v-if="previewIssue?.positions" class="conflict-locations">
          <button v-for="row in previewIssue.positions" :key="positionKey(row)" class="button small quiet"
            :disabled="locked" @click="locate(row)">{{ row.title }} · 第 {{ row.line }} 行 · {{ row.original }}</button>
        </div>
        <button v-else-if="draft.issue && !draft.issue.stalePreview" class="button small quiet" @click="emit('issue', draft.issue)">定位冲突</button>
        <template v-if="preview && affected.length && !preview.compact">
          <p v-if="mergeTarget" class="count">{{ target ? `${target.primary} ${target.code} → ` : '' }}{{ mergeTarget.primary }} {{ mergeTarget.code }}</p>
          <div v-if="mergeTarget && !merging" class="toolbar">
            <button v-if="draft.resolution?.mode === 'whole' && !wordChanged" class="button small quiet" :disabled="locked"
              @click="draft.resolution = null">选择要改绑的位置</button>
            <button class="button small quiet" :disabled="locked" @click="returnToCode">返回改代号</button>
          </div>
          <details class="impact-details" :open="merging">
            <summary class="impact-title">影响预览 <span>{{ affected.length }} 份 · {{ affectedCount }} 处</span>
              <span v-if="restoredCount" class="impact-warning">· {{ restoredCount }} 段恢复原文</span>
            </summary>
            <p v-if="removedCount" class="impact-restored-count">{{ removedCount }} 处旧标注将移除</p>
            <div class="impact-entries" role="region" aria-label="影响明细" tabindex="0">
              <section v-for="doc in affected" :key="doc.materialId" class="impact-material">
                <h4>{{ doc.title }}</h4>
                <article v-for="change in doc.changes" :key="change.start" class="impact-entry">
                  <button type="button" class="button small quiet impact-locate" :disabled="locked"
                    @click="emit('jump', { materialId: doc.materialId, itemId: null, start: change.start, end: change.end })">第 {{ change.line }} 行 · 定位原文</button>
                  <dl>
                    <dt>改前</dt><dd>{{ change.before }}</dd>
                    <dt>改后</dt><dd><template v-for="(part, index) in change.after" :key="index"><mark v-if="part.restored" title="恢复显示的原文">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></dd>
                  </dl>
                </article>
              </section>
            </div>
          </details>
        </template>
        <p v-else-if="!preview && !error && !previewIssue && previewing"
          class="impact-wait" role="status">正在更新影响预览…</p>
      </div>
      <div class="apply-bar" :class="{ 'edit-apply': editing }">
        <span class="destination" :title="editing ? editSummary : destination">{{ editing ? editSummary : (destination || (merging ? '' : `已选 ${selectedRows.length} 处`)) }}</span>
        <button class="button primary" :disabled="!canApply" @click="emit('apply')">{{ applyLabel }}</button>
      </div>
    </div>
  </section>
</template>

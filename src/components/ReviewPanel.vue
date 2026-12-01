<script setup lang="ts">
import { computed, nextTick, ref } from 'vue';
import { mappingCategories, mappingCategory, mappingTerms, matchMapping, type MappingCategory } from '../mapping-search';
import type { MappingScope } from '../../engine/preferences';
import { categoryColor, type Group, type Issue, type Material, type Occurrence } from '../model';
import MappingMenu from './MappingMenu.vue';
import OccurrenceList from './OccurrenceList.vue';

const props = defineProps<{
  material: Material | null; groups: Group[]; pending: Occurrence[]; issues: Issue[];
  selected: number | null; locked: boolean; opening: boolean; canUndo: boolean; scope: MappingScope;
}>();
const category = defineModel<MappingCategory>('category', {required: true});
const emit = defineEmits<{
  jump: [row: Occurrence]; issue: [issue: Issue]; undo: []; create: [];
  group: [action: 'edit' | 'supplement' | 'merge' | 'delete', group: Group];
  term: [action: 'edit' | 'supplement' | 'primary' | 'rebind' | 'remove', group: Group, word: string, rows: Occurrence[]];
  addTerm: [group: Group];
  positionAction: [action: 'range' | 'bind' | 'keep', row: Occurrence];
  scope: [scope: MappingScope, remember: boolean];
}>();

const query = ref('');
const showPending = ref(false);
const groupId = ref<string | null>(null);
const termFilter = ref('');
const expanded = ref(false);
const list = ref<HTMLElement>();
const positionList = ref<InstanceType<typeof OccurrenceList>>();
const search = computed(() => query.value.trim().toLocaleLowerCase());
const scope = computed(() => props.material ? props.scope : 'all');
const belongs = (row: Occurrence) => scope.value === 'all' || row.materialId === props.material?.id;
const isCurrent = (row: Occurrence) => row.materialId === props.material?.id && row.itemId === props.selected;

const filtered = computed(() => props.groups.flatMap(group => {
  if (category.value !== 'all' && mappingCategory(group.type) !== category.value) return [];
  const scoped = scope.value === 'all' ? group.occurrences : group.occurrences.filter(belongs);
  if (!scoped.length && (scope.value === 'current' || group.occurrences.length)) return [];
  const {found, terms} = matchMapping(group, search.value, scoped);
  const words = mappingTerms(group);
  if (!words.has(group.primary)) words.set(group.primary, []);
  const entries = [...words].map(([word, rows]) => ({word, rows}))
    .sort((a, b) => Number(b.word === group.primary) - Number(a.word === group.primary));
  return found ? [{ group, matched: terms, count: scoped.length, entries }] : [];
}));
const pending = computed(() => props.pending.filter(belongs));
const mapping = computed(() => showPending.value ? null : props.groups.find(group => group.id === groupId.value));
const terms = computed(() => mapping.value ? mappingTerms(mapping.value) : new Map<string, Occurrence[]>());
const multiTerm = computed(() => !!mapping.value &&
  (terms.value.size > 1 || terms.value.size === 1 && !terms.value.has(mapping.value.primary)));
const positions = computed(() => {
  const rows = showPending.value ? pending.value : (termFilter.value
    ? terms.value.get(termFilter.value) ?? [] : mapping.value?.occurrences ?? []).filter(belongs);
  return [...rows].sort((a, b) => Number(a.materialId) - Number(b.materialId) || a.start - b.start);
});
const activeIndex = computed(() => positions.value.findIndex(isCurrent));
const hidden = computed(() => !!mapping.value && !filtered.value.some(entry => entry.group.id === mapping.value?.id));

function selectGroup(id: string) {
  if (groupId.value !== id || showPending.value) expanded.value = true;
  showPending.value = false;
  groupId.value = id;
  termFilter.value = '';
  resetPositionScroll();
}
function toggleWords(id: string) {
  if (mapping.value?.id !== id) selectGroup(id);
  else {
    expanded.value = !expanded.value;
    if (!expanded.value) selectGroup(id);
  }
}
function selectTerm(word: string) {
  termFilter.value = termFilter.value === word ? '' : word;
  resetPositionScroll();
}

function resetPositionScroll() {
  positionList.value?.resetScroll();
}

async function reveal() {
  await nextTick();
  list.value?.querySelector('.mapping-selected')?.scrollIntoView({ block: 'nearest' });
  await positionList.value?.revealCurrent();
}
async function showGroup(id: string) {
  await nextTick();
  const group = props.groups.find(item => item.id === id);
  if (!group) return;
  selectGroup(id);
  if (category.value !== 'all') category.value = mappingCategory(group.type);
  const scoped = group.occurrences.filter(belongs);
  if (!scoped.length && scope.value === 'current') emit('scope', 'all', false);
  if (!matchMapping(group, search.value, scoped.length ? scoped : group.occurrences).found) query.value = '';
  await reveal();
}
function showCurrent() {
  if (groupId.value) void showGroup(groupId.value);
}
function chooseCategory(event: Event) {
  category.value = (event.currentTarget as HTMLSelectElement).value as MappingCategory;
  const group = props.groups.find(item => item.id === groupId.value);
  if (group && category.value !== 'all' && mappingCategory(group.type) !== category.value) {
    groupId.value = null;
    termFilter.value = '';
    resetPositionScroll();
  }
}
function chooseScope(event: Event) {
  const input = event.currentTarget as HTMLSelectElement;
  const scope = input.value as MappingScope;
  input.value = props.scope;
  emit('scope', scope, true);
}
defineExpose({ selectGroup, reveal, showGroup });
</script>

<template>
  <section class="card review" aria-label="映射清单">
    <div class="review-heading">
      <h2>映射清单</h2>
      <button class="button small" :disabled="locked || opening || material?.status !== 'ready'" @click="emit('create')">＋ 新建映射</button>
    </div>
    <div class="mapping-filters">
      <input v-model="query" type="search" aria-label="搜索映射" placeholder="搜索原词、别称或代号">
      <select :value="scope" aria-label="映射材料范围" :disabled="!material" @change="chooseScope">
        <option value="all">全部材料</option><option value="current">本份材料</option>
      </select>
      <select :value="category" aria-label="映射类别" @change="chooseCategory">
        <option v-for="(label, value) in mappingCategories" :key="value" :value="value">{{ label }}</option>
      </select>
    </div>
    <div class="review-filters">
      <button class="button small quiet" :aria-pressed="showPending" @click="showPending = !showPending">待核 {{ pending.length }}</button>
      <button v-if="canUndo" class="button small quiet" :disabled="locked || opening" @click="emit('undo')">撤销上次订正</button>
    </div>
    <div v-if="issues.length" class="issue-list">
      <h3>输出检查</h3>
      <button v-for="(issue, i) in issues" :key="i" @click="emit('issue', issue)">{{ issue.message }}</button>
    </div>
    <div v-if="hidden" class="hidden-mapping"><button class="button small quiet" @click="showCurrent">查看所属映射</button></div>
    <div ref="list" class="review-list">
      <p v-if="!filtered.length" class="muted-empty">{{ search || category !== 'all' || groups.length ? '没有匹配的映射' : '没有映射' }}</p>
      <div v-for="{group, matched, count, entries} in filtered" :key="group.id" class="mapping"
        :class="{ 'mapping-selected': mapping?.id === group.id }">
        <div class="mapping-row">
          <button v-if="entries.length > 1" class="button quiet small mapping-chevron"
            :aria-label="`${group.primary}的词条`" :aria-expanded="mapping?.id === group.id && expanded" @click="toggleWords(group.id)">
            <span aria-hidden="true">{{ mapping?.id === group.id && expanded ? '▾' : '▸' }}</span>
          </button>
          <button class="mapping-toggle" :aria-pressed="mapping?.id === group.id" @click="selectGroup(group.id)"
            @dblclick="!locked && emit('group', 'edit', group)">
            <span class="mapping-title"><strong :title="group.primary">{{ group.primary }}</strong><span class="mapping-arrow"> → </span><span class="chip" :class="categoryColor(group.type)" :title="group.code">{{ group.code }}</span></span>
          </button>
          <div class="mapping-actions">
            <span class="mapping-count"><template v-if="entries.length > 1">{{ entries.length }} 词 · </template>{{ count }} 处</span>
            <button class="button small quiet edit-mapping-button" :disabled="locked" @click="selectGroup(group.id); emit('group', 'edit', group)">编辑</button>
            <MappingMenu :label="`${group.primary}的映射操作`" :disabled="locked">
              <button v-if="group.occurrences.length && groups.length > 1" @click="emit('group', 'merge', group)">合并到其他映射</button>
              <button v-if="material" @click="emit('group', 'supplement', group)">补找未脱敏位置</button>
              <button class="danger" @click="emit('group', 'delete', group)">取消脱敏</button>
            </MappingMenu>
          </div>
        </div>
        <div v-if="matched.length || count !== group.occurrences.length" class="mapping-meta">
          <span v-if="matched.length">命中 {{ matched.join('、') }}</span>
          <span v-if="count !== group.occurrences.length" class="scope-count">本份 {{ count }} 处 / 共 {{ group.occurrences.length }} 处</span>
        </div>
        <div v-if="entries.length > 1 && mapping?.id === group.id && expanded" class="mapping-terms" role="group" aria-label="词条">
          <div v-for="{word, rows} in entries" :key="word" class="mapping-term" :class="{ 'term-selected': termFilter === word }">
            <button class="term-toggle" :aria-pressed="termFilter === word" @click="selectTerm(word)">
              <strong :title="word"><span v-if="word === group.primary" title="恢复原词" aria-label="恢复原词">★ </span>{{ word }}</strong>
              <span>{{ rows.filter(belongs).length }} 处</span>
            </button>
            <MappingMenu :label="`${word}的词条操作`" :disabled="locked">
              <button @click="emit('term', 'edit', group, word, rows)">编辑此词</button>
              <button @click="emit('term', 'supplement', group, word, rows)">补找未脱敏位置</button>
              <template v-if="rows.length">
                <button v-if="word !== group.primary" @click="emit('term', 'primary', group, word, rows)">设为恢复原词</button>
                <button @click="emit('term', 'rebind', group, word, rows)">拆出或改绑</button>
                <button class="danger" @click="emit('term', 'remove', group, word, rows)">取消此词脱敏</button>
              </template>
            </MappingMenu>
          </div>
        </div>
      </div>
    </div>
    <section v-if="showPending || (mapping && !hidden)" class="mapping-positions" :aria-label="showPending ? '待核位置' : '出现位置'">
      <div class="position-heading">
        <h3>{{ showPending ? '待核位置' : '出现位置' }}</h3>
        <button v-if="mapping && !multiTerm && material" class="button small quiet" :disabled="locked || opening"
          @click="emit('addTerm', mapping)">＋ 归并其他词</button>
      </div>
      <OccurrenceList ref="positionList" :rows="positions" :current-index="activeIndex" :disabled="locked" @locate="emit('jump', $event)">
        <p class="muted-empty">{{ showPending ? '当前范围没有待核位置' : '当前范围没有出现位置' }}</p>
        <template v-if="!showPending" #detail="{row}">
          <template v-if="row.replacement !== mapping?.code"> · {{ row.replacement }}</template>
        </template>
        <template v-if="!showPending" #active="{row}">
          <div class="occurrence-actions">
            <button class="button small quiet" :disabled="locked || opening" @click="emit('positionAction', 'range', row)">改范围</button>
            <button class="button small quiet" :disabled="locked || opening" @click="emit('positionAction', 'bind', row)">换映射</button>
            <button class="button small quiet" :disabled="locked || opening" @click="emit('positionAction', 'keep', row)">不脱敏</button>
          </div>
        </template>
      </OccurrenceList>
      <div v-if="mapping && positions.length" class="item-nav">
        <button class="button small quiet" :disabled="locked || opening || activeIndex <= 0" @click="emit('jump', positions[activeIndex - 1]!)">↑ 上一处</button>
        <button class="button small quiet" :disabled="locked || opening || activeIndex >= positions.length - 1" @click="emit('jump', positions[activeIndex + 1]!)">↓ 下一处</button>
        <span>{{ activeIndex < 0 ? '–' : activeIndex + 1 }} / {{ positions.length }}</span>
      </div>
    </section>
  </section>
</template>

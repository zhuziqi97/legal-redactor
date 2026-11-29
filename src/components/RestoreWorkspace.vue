<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { restoreText, type RestoreOccurrence } from '../../engine/restore';
import TextLines from './TextLines.vue';
import { correspondingSpans, useComparison } from '../comparison';
import { prettyError, type Group, type SourceFile, type ViewOptions } from '../model';
import { copyTextSelection, type TextPiece } from '../positions';

const props = defineProps<{ groups: Group[]; notice: { text: string; error: boolean }; active: boolean; viewOptions?: ViewOptions }>();
const emit = defineEmits<{ notice: [text: string, error?: boolean, brief?: boolean] }>();
const api = window.redaction;
const text = ref('');
const source = ref<Pick<SourceFile, 'title' | 'path'> | null>(null);
const encodingTitle = ref('');
const busy = ref(false);
const editing = ref(true);
const wrap = computed(() => props.viewOptions?.wrap !== false);
const editor = ref<HTMLTextAreaElement>();
const workbench = ref<HTMLElement>();
const inputScroll = ref<HTMLElement>();
const outputScroll = ref<HTMLElement>();
const sides = ['input', 'output'] as const;
const selected = ref<number | null>(null);
const result = computed(() => restoreText(text.value, props.groups));
const unmatched = computed(() => result.value.occurrences.filter(row => row.value === null).length);
const unmatchedOnly = ref(false);
const selectedCode = computed(() => selected.value === null ? null : result.value.occurrences[selected.value]?.code);

const inputParts = computed(() => {
  const parts: TextPiece<RestoreOccurrence>[] = [];
  let cursor = 0;
  for (const occurrence of result.value.occurrences) {
    if (cursor < occurrence.start) parts.push({ text: text.value.slice(cursor, occurrence.start) });
    parts.push({ text: occurrence.code, item: occurrence });
    cursor = occurrence.end;
  }
  if (cursor < text.value.length) parts.push({ text: text.value.slice(cursor) });
  return parts;
});
const outputParts = computed(() => inputParts.value.map(piece =>
  piece.item?.value != null ? { ...piece, text: piece.item.value } : piece));
const spans = computed(() => correspondingSpans(inputParts.value, outputParts.value));
const comparison = useComparison(inputScroll, outputScroll, () => props.viewOptions,
  () => props.active && !editing.value, () => spans.value);
let editStart: { text: string; position: number } | undefined;
const mappings = computed(() => {
  const rows = new Map<string, RestoreOccurrence[]>();
  for (const occurrence of result.value.occurrences) {
    const entries = rows.get(occurrence.code);
    if (entries) entries.push(occurrence);
    else rows.set(occurrence.code, [occurrence]);
  }
  return [...rows.values()];
});
const visibleMappings = computed(() => unmatchedOnly.value ? mappings.value.filter(rows => rows[0].value === null) : mappings.value);
watch(result, () => { selected.value = null; });

async function select(occurrence: RestoreOccurrence, event?: MouseEvent) {
  if (event && window.getSelection()?.isCollapsed === false) return;
  editing.value = false;
  selected.value = occurrence.id;
  await nextTick();
  const first = mappings.value.find(rows => rows[0].code === occurrence.code)?.[0];
  workbench.value?.querySelector(`[data-restore-group="${first?.id}"]`)?.scrollIntoView({ block: 'nearest' });
  for (const pane of [inputScroll.value, outputScroll.value]) {
    pane?.querySelector(`mark[data-restore-item="${occurrence.id}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  comparison.pinLines(0, occurrence);
  comparison.rememberScroll();
}

async function edit() {
  const scrollTop = inputScroll.value?.scrollTop ?? 0;
  const scrollLeft = inputScroll.value?.scrollLeft ?? 0;
  const position = comparison.position(0) ?? 0;
  editStart = { text: text.value, position };
  editing.value = true;
  await nextTick();
  const area = editor.value;
  if (!area) return;
  const unit = text.value.slice(0, position).replace(/\r\n?/gu, '\n').length;
  area.focus({ preventScroll: true });
  area.setSelectionRange(unit, unit);
  area.scrollTo(scrollLeft, scrollTop);
}

async function finishEdit() {
  const position = editStart?.text === text.value ? editStart.position : (editor.value?.selectionStart ?? 0);
  const horizontal = editor.value?.scrollLeft ?? 0;
  editing.value = false;
  editStart = undefined;
  await nextTick();
  if (inputScroll.value) inputScroll.value.scrollLeft = horizontal;
  comparison.goTo(0, position);
  comparison.follow(0);
}

function setScroll(side: 'input' | 'output', element: unknown) {
  const pane = side === 'input' ? inputScroll : outputScroll;
  pane.value = element instanceof HTMLElement ? element : undefined;
}

function setEditor(element: unknown) {
  editor.value = element instanceof HTMLTextAreaElement ? element : undefined;
}

function cancelEncoding() {
  api.clearImport('restore');
  encodingTitle.value = '';
}

async function paste(event: ClipboardEvent) {
  const area = editor.value;
  const pasted = event.clipboardData?.getData('text/plain');
  if (!area || !pasted || area.selectionStart !== 0 || area.selectionEnd !== area.value.length) return;
  event.preventDefault();
  source.value = null;
  cancelEncoding();
  text.value = pasted;
  editing.value = false;
  editStart = undefined;
  await resetScroll();
}

async function resetScroll() {
  await nextTick();
  for (const pane of [inputScroll.value, outputScroll.value]) if (pane) pane.scrollTo(0, 0);
  comparison.rememberScroll();
}

async function useFile(file: SourceFile) {
  source.value = { title: file.title, path: file.path };
  text.value = file.text;
  encodingTitle.value = '';
  editing.value = false;
  editStart = undefined;
  await resetScroll();
}

async function openFile(retry = false) {
  if (busy.value) return;
  busy.value = true;
  emit('notice', '');
  try {
    const file = retry ? await api.decodeImport('restore') : await api.open('restore');
    if (!file) return;
    if ('requiresEncoding' in file) encodingTitle.value = file.title;
    else await useFile(file);
  } catch (error) {
    if (!retry) encodingTitle.value = '';
    emit('notice', prettyError(error), true);
  } finally {
    busy.value = false;
  }
}

async function output(kind: 'copy' | 'file') {
  if (busy.value || !text.value.trim()) return;
  busy.value = true;
  try {
    const output = result.value.output;
    if (kind === 'copy') {
      await api.copy(output);
      emit('notice', '已复制到剪贴板', false, true);
    } else {
      const file = source.value;
      const path = await api.save(output, file ? [file.path] : [], file ? `${file.title}_恢复.txt` : '恢复文本.txt', 'restore');
      if (path) emit('notice', '已导出 TXT', false, true);
    }
  } catch (error) {
    emit('notice', prettyError(error), true);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="workspace-main restore-workspace" :data-reading-font="viewOptions?.font"
    :style="{ '--reading-size': (viewOptions?.fontSize ?? 15) + 'px' }">
    <div v-if="notice.text" class="notice" :class="{ error: notice.error }" role="status">{{ notice.text }}</div>
    <div v-if="encodingTitle" class="notice" role="status">
      <span>「{{ encodingTitle }}」需要选择编码</span>
      <div class="toolbar">
        <button class="button small" :disabled="busy" @click="openFile(true)">简体中文（GB18030）</button>
        <button class="button small quiet" :disabled="busy" @click="cancelEncoding">取消</button>
      </div>
    </div>
    <div ref="workbench" class="workbench">
      <section class="reader" aria-label="恢复对照">
        <div class="panes">
          <article v-for="side in sides" :key="side" class="pane" :aria-label="side === 'input' ? '待恢复文本' : '恢复预览'">
            <div class="pane-title output-heading">
              <span v-if="side === 'input'">待恢复文本</span>
              <span v-else>恢复预览</span>
              <div v-if="side === 'input'" class="toolbar pane-output-actions">
                <button class="button small" :disabled="busy" @click="openFile()">打开 TXT</button>
                <button v-if="!editing" class="button small" :disabled="busy" @click="edit">编辑</button>
                <button v-else-if="text" class="button small" :disabled="busy" @click="finishEdit">完成</button>
              </div>
              <div v-else class="toolbar pane-output-actions">
                <button class="button small" :disabled="busy || !text.trim()" @click="output('copy')">复制文本</button>
                <button class="button small primary" :disabled="busy || !text.trim()" @click="output('file')">导出 TXT</button>
              </div>
            </div>
            <textarea v-if="side === 'input' && editing" :ref="setEditor" v-model="text"
              class="restore-editor document-text" :class="{ 'without-wrap': !wrap }" aria-label="待恢复文本"
              :wrap="wrap ? 'soft' : 'off'" placeholder="粘贴待恢复文本" @paste="paste"></textarea>
            <div v-else :ref="element => setScroll(side, element)" class="pane-scroll" :class="{ 'without-wrap': !wrap }"
              @scroll.passive="comparison.onScroll(side === 'input' ? 0 : 1)"
              @pointerover="comparison.hoverLine(side === 'input' ? 0 : 1, $event)" @pointerleave="comparison.leaveLine"
              @click="comparison.clickLine(side === 'input' ? 0 : 1, $event)">
              <div class="document-text" :data-restore-text="side" tabindex="0" @copy="copyTextSelection"><TextLines
                :pieces="side === 'input' ? inputParts : outputParts" :numbers="!!viewOptions?.lineNumbers" :newlines="viewOptions?.newlines !== false">
                <template #mark="{ item, text: part, continued }"><mark :data-restore-item="item.id"
                  :class="['color-person', { 'review-state': item.value === null, selected: selected === item.id }]"
                  role="button" :tabindex="continued ? -1 : 0"
                  :aria-label="item.value === null ? '未匹配 ' + item.code : item.code + ' → ' + item.value"
                  @click="select(item, $event)" @keydown.enter.prevent="select(item)" @keydown.space.prevent="select(item)"
                >{{ part }}</mark></template>
              </TextLines></div>
            </div>
          </article>
        </div>
      </section>
      <section class="card review" aria-label="恢复映射清单">
        <header class="review-heading">
          <h2>映射清单</h2>
          <div v-if="result.occurrences.length" class="toolbar" aria-label="筛选恢复映射">
            <button class="button small quiet" :aria-pressed="!unmatchedOnly" @click="unmatchedOnly = false">全部</button>
            <button class="button small quiet" :aria-pressed="unmatchedOnly" @click="unmatchedOnly = true">未匹配 {{ unmatched }}</button>
          </div>
        </header>
        <div class="review-list">
          <p v-if="text.trim() && !mappings.length" class="muted-empty">没有可匹配的代号</p>
          <p v-else-if="unmatchedOnly && !visibleMappings.length" class="muted-empty">没有未匹配的代号</p>
          <div v-for="rows in visibleMappings" :key="rows[0].code" class="mapping">
            <button class="mapping-toggle restore-mapping" :data-restore-group="rows[0].id"
              :aria-expanded="selectedCode === rows[0].code" @click="select(rows[0])">
              <span class="mapping-title">
                <strong>{{ rows[0].code }}</strong>
                <template v-if="rows[0].value !== null">
                  <span class="mapping-arrow"> → </span><span>{{ rows[0].value }}</span>
                </template>
                <span v-else class="chip group-review">未匹配</span>
              </span>
              <span class="count">{{ rows.length }} 处</span>
            </button>
            <template v-if="selectedCode === rows[0].code">
              <button v-for="(row, index) in rows" :key="row.id" class="occurrence" :class="{ current: selected === row.id }"
                @click="select(row)">第 {{ row.line }} 行 · 第 {{ index + 1 }} 处</button>
            </template>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.restore-editor { flex: 1; min-height: 0; width: 100%; border: 0; border-radius: 0; resize: none; padding: 13px 17px; }
.restore-editor:focus-visible { outline-offset: -2px; }
.restore-mapping:hover { background: var(--surface); }
.restore-mapping[aria-expanded="true"] { background: var(--accent-soft); }
.restore-mapping:focus-visible { outline-offset: -2px; }
.restore-mapping { width: 100%; justify-content: space-between; }
.restore-mapping .count { flex: none; }
.restore-mapping .group-review { margin-inline-start: 6px; }
</style>

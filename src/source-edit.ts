import { computed, ref, watch, type Ref } from 'vue';
import type { RedactionAPI } from '../electron/contract';
import type { useAnalysisQueue } from './analysis-queue';
import type DecisionDialog from './components/DecisionDialog.vue';
import { prettyError, type Workspace } from './model';

type SourceEditOptions = {
  material: Readonly<Ref<Workspace['current']>>;
  busy: Readonly<Ref<boolean>>;
  analysis: ReturnType<typeof useAnalysisQueue>;
  adjustmentOpen: () => boolean;
  clearQuick: () => void;
  run: RedactionAPI['engine'];
  adopt: (result: Workspace, reset?: boolean) => void;
  announce: (text?: string, error?: boolean, brief?: boolean) => void;
};

export function useSourceEdit({ material, busy, analysis, adjustmentOpen, clearQuick, run, adopt, announce }: SourceEditOptions) {
  const api = window.redaction;
  const { scanning, queued, scanPhases, scanErrors, startNextAnalysis } = analysis;
  const discardSourceDialog = ref<InstanceType<typeof DecisionDialog>>();
  const sourceEdit = ref<{ id: string; revision: number; base: string; text: string } | null>(null);
  const sourceDirty = computed(() => !!sourceEdit.value && sourceEdit.value.text !== sourceEdit.value.base);
  const sourceError = ref('');
  const revising = ref(false);
  watch(sourceDirty, dirty => api.setDraftDirty(dirty), {flush: 'sync'});

  function confirmSourceDiscard(action: 'switch' | 'add') {
    return discardSourceDialog.value?.ask({
      title: '原文有未应用的修改',
      detail: action === 'switch' ? '要放弃修改并切换材料吗？' : '要放弃修改并添加新材料吗？',
      accept: action === 'switch' ? '放弃并切换' : '放弃并添加', cancel: '取消', focusCancel: true,
    });
  }

  function beginSourceEdit() {
    const doc = material.value;
    if (!doc || busy.value || scanning.value === doc.id || queued.value.includes(doc.id) || adjustmentOpen()) return;
    clearQuick();
    sourceError.value = '';
    sourceEdit.value = {id: doc.id, revision: doc.revision, base: doc.text, text: doc.text};
  }

  function endSourceEdit() {
    sourceEdit.value = null;
    sourceError.value = '';
  }

  async function applySourceEdit() {
    const edit = sourceEdit.value;
    if (!edit || !sourceDirty.value || !edit.text.trim() || busy.value || scanning.value) return;
    const {id, revision, text} = edit;
    revising.value = true;
    scanning.value = id;
    scanPhases[id] = '正在识别修改范围';
    sourceError.value = '';
    announce();
    try {
      const result = await run({op: 'reviseMaterial', materialId: id, revision, text});
      adopt(result.view, true);
      delete scanErrors[id];
      endSourceEdit();
      announce('已应用原文修改', false, true);
    } catch (error) {
      const message = prettyError(error);
      sourceError.value = message.includes('已取消') ? '已取消识别，可继续编辑或重新提交。' : message;
    } finally {
      delete scanPhases[id];
      scanning.value = null;
      revising.value = false;
      void startNextAnalysis();
    }
  }

  return { sourceEdit, sourceDirty, sourceError, revising, discardSourceDialog, confirmSourceDiscard,
    beginSourceEdit, endSourceEdit, applySourceEdit };
}

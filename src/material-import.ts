import { computed, nextTick, onUnmounted, reactive, ref, type Ref } from 'vue';
import { prettyError, type SourceFile } from './model';

export function useMaterialImport(busy: Ref<boolean>, clearQuick: () => void) {
  const api = window.redaction;
  const importDialog = ref<HTMLDialogElement>();
  const inputText = ref<HTMLTextAreaElement>();
  const input = reactive({ title: '', text: '', path: null as string | null });
  const importFilename = computed(() => input.path?.split(/[\\/]/).at(-1));
  const openingImport = ref(false);
  const extractingWord = ref(false);
  const importEncodingTitle = ref('');
  const importError = ref('');
  const importPreview = computed(() => {
    const text = input.text;
    if (!input.path || text.length <= 300_000) return null;
    let count = 0;
    let end = 0;
    for (const character of text) {
      if (++count <= 20_000) end += character.length;
    }
    return count > 300_000 ? { count, excerpt: text.slice(0, end) } : null;
  });
  const previewText = computed({
    get: () => importPreview.value?.excerpt ?? input.text,
    set: (text: string) => { input.text = text; },
  });
  let pasteDraft = { title: '', text: '' };

  function showImport() {
    if (busy.value) return;
    clearQuick();
    Object.assign(input, { title: '', text: '', path: null });
    pasteDraft = { title: '', text: '' };
    importEncodingTitle.value = '';
    importError.value = '';
    importDialog.value?.showModal();
    inputText.value?.focus();
  }
  function adoptImport({ title, text, path }: SourceFile) {
    if (!input.path) pasteDraft = { title: input.title, text: input.text };
    Object.assign(input, { title, text, path });
    importEncodingTitle.value = '';
  }

  onUnmounted(api.onWordExtracting(() => {
    if (!openingImport.value) return;
    importEncodingTitle.value = '';
    extractingWord.value = true;
  }));

  async function pickFile() {
    if (busy.value) return;
    busy.value = true;
    openingImport.value = true;
    importError.value = '';
    try {
      const file = await api.open();
      if (file && 'requiresEncoding' in file) importEncodingTitle.value = file.title;
      else if (file) adoptImport(file);
    } catch (error) {
      importEncodingTitle.value = '';
      importError.value = prettyError(error);
    } finally {
      extractingWord.value = false;
      openingImport.value = false;
      busy.value = false;
    }
  }
  function cancelImport() {
    if (extractingWord.value) api.cancelWordImport();
    else if (!busy.value) importDialog.value?.close();
  }
  async function readSimplifiedChinese() {
    if (busy.value) return;
    busy.value = true;
    importError.value = '';
    try {
      const file = await api.decodeImport();
      if (file) adoptImport(file);
    } catch (error) {
      importError.value = prettyError(error);
    } finally {
      busy.value = false;
    }
  }
  function clearImport() {
    api.clearImport();
    Object.assign(input, { title: '', text: '', path: null });
    pasteDraft = { title: '', text: '' };
    importEncodingTitle.value = '';
    importError.value = '';
  }

  function pasteInstead() {
    api.clearImport();
    if (input.path) Object.assign(input, pasteDraft, { path: null });
    importEncodingTitle.value = '';
    importError.value = '';
    void nextTick(() => inputText.value?.focus());
  }

  onUnmounted(() => {
    api.clearImport();
    if (extractingWord.value) api.cancelWordImport();
  });
  return {
    importDialog, inputText, input, importFilename, openingImport, extractingWord, importEncodingTitle,
    importError, importPreview, previewText, showImport, pickFile, cancelImport, readSimplifiedChinese, clearImport, pasteInstead,
  };
}

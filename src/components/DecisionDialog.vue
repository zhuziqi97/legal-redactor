<script setup lang="ts">
import { nextTick, onUnmounted, ref, shallowRef, useId } from 'vue';

type Decision = { title: string; detail?: string; accept: string; cancel?: string; focusCancel?: boolean };
const dialog = ref<HTMLDialogElement>();
const choice = shallowRef<Decision>();
const titleId = useId();
const detailId = useId();
let resolveChoice: ((accepted: boolean) => void) | undefined;

function finish(accepted: boolean) {
  const resolve = resolveChoice;
  resolveChoice = undefined;
  choice.value = undefined;
  resolve?.(accepted);
}

function ask(options: Decision): Promise<boolean> {
  if (resolveChoice) return Promise.resolve(false);
  return new Promise(resolve => {
    resolveChoice = resolve;
    choice.value = options;
    void nextTick(() => {
      if (!dialog.value) return finish(false);
      dialog.value.returnValue = '';
      dialog.value.showModal();
    });
  });
}

onUnmounted(() => finish(false));
defineExpose({ ask });
</script>

<template>
  <dialog ref="dialog" class="confirm-close-dialog" :aria-labelledby="titleId" :aria-describedby="choice?.detail ? detailId : undefined"
    @close="finish(dialog?.returnValue === 'accept')">
    <form v-if="choice" method="dialog" class="dialog-form">
      <div class="dialog-heading"><h2 :id="titleId">{{ choice.title }}</h2></div>
      <p v-if="choice.detail" :id="detailId" class="decision-detail">{{ choice.detail }}</p>
      <div class="dialog-actions">
        <button v-if="choice.cancel" type="submit" value="cancel" class="button" :autofocus="choice.focusCancel">{{ choice.cancel }}</button>
        <button type="submit" value="accept" class="button primary" :autofocus="!choice.focusCancel">{{ choice.accept }}</button>
      </div>
    </form>
  </dialog>
</template>

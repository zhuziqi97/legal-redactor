export function createDecisionQueue<Decision>(show: (decision: Decision) => void, clear: () => void) {
  type Pending = { decision: Decision; resolve: (accepted: boolean) => void };
  const pending: Pending[] = [];
  let active: Pending | undefined;
  let disposed = false;

  function showNext() {
    active = pending.shift();
    if (active) show(active.decision);
    else clear();
  }

  function ask(decision: Decision) {
    if (disposed) return Promise.resolve(false);
    return new Promise<boolean>(resolve => {
      pending.push({ decision, resolve });
      if (!active) showNext();
    });
  }

  function finish(accepted: boolean) {
    if (!active) return;
    active.resolve(accepted);
    showNext();
  }

  function dispose() {
    disposed = true;
    active?.resolve(false);
    active = undefined;
    for (const entry of pending.splice(0)) entry.resolve(false);
    clear();
  }

  return { ask, finish, dispose };
}

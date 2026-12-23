import "@testing-library/jest-dom/vitest";
import { registerMockApiCleanup } from "./mockApi";

registerMockApiCleanup();

/**
 * jsdom 31 implements HTMLDialogElement only as a reflected `open` attribute: there is no
 * `showModal()` or `close()`. This shim is deliberately small. It covers: open as modal (with the
 * browser's checks), focus the first control, Escape fires `cancel` and then closes unless
 * cancel is prevented, `returnValue`, and the `close` event.
 *
 * Modal state: a dialog counts as modal only from `showModal()` until the first of: `close()`,
 * removal of its `open` attribute (also when it is set again by hand afterwards; setting it
 * again while it is still present changes nothing), or its removal from the document (detached,
 * moved, or an ancestor removed). A browser also stops treating a dialog as modal in those cases.
 * The shim watches for them with a MutationObserver per modal dialog and, on `showModal()`, reads
 * the pending records synchronously (`takeRecords`), so the answer does not depend on microtask
 * timing. This is an approximation of the browser's own bookkeeping, not a copy of it.
 *
 * Escape: only the innermost modal dialog around the event target handles it (a nested dialog
 * closes alone). If that dialog's `cancel` is prevented, no outer dialog reacts either.
 *
 * What it does NOT model (check these in the browser: manual smoke test now, end-to-end tests
 * in S7), so never write application code to compensate for them:
 * - No top layer and no inertness of the page behind the dialog.
 * - No focus trapping (Tab can leave the dialog).
 * - No focus restoration: a browser returns focus to the previously focused element on close.
 * - No `autofocus` handling and no check of visibility: `showModal()` calls `focus()` on the
 *   first element matching a fixed list of control selectors, in document order. If that
 *   element is disabled or hidden, jsdom's `focus()` does nothing and focus stays where it was;
 *   the shim does NOT go on to the next control.
 * - Modality is judged from mutation records when they are read, not at the moment of each
 *   mutation. So if an ancestor of a modal dialog is removed and the dialog is moved out of
 *   that ancestor within the same mutation batch, the removal record no longer "contains" the
 *   dialog and the shim may still treat it as modal, where a browser would not. Not handled on
 *   purpose; do not rely on it either way.
 * - No `form method="dialog"` (submitting a form does not close the dialog).
 * - Backdrop clicks and `closedby` are not handled; `show()` is not shimmed.
 * - Intentional timing difference: browsers queue the `close` event as a task; this shim fires
 *   it synchronously inside `close()`. Do not depend on that ordering.
 */
if (typeof HTMLDialogElement !== "undefined" && typeof HTMLDialogElement.prototype.showModal !== "function") {
  const FOCUSABLE = "button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])";

  // dialogs currently open *as modal* through this shim, with the observer that watches them
  const modal = new WeakMap<HTMLDialogElement, MutationObserver>();

  // One shared function: adding it again is a no-op, and dropModal() removes it, so repeated
  // open/close cycles never stack Escape listeners.
  // Escape events already taken by a dialog. The keydown bubbles through every dialog around the
  // target; the decision is made once, by the first (innermost) one. Without this, an outer
  // dialog would see the inner one already closed and take the same Escape for itself.
  const escapeHandled = new WeakSet<Event>();

  const onEscape = (event: KeyboardEvent) => {
    const dialog = event.currentTarget as HTMLDialogElement;
    if (event.key !== "Escape" || escapeHandled.has(event)) return;
    if (innermostModal(event.target) !== dialog) return;
    escapeHandled.add(event); // also when `cancel` is prevented below: no outer dialog reacts
    const cancel = new Event("cancel", { cancelable: true });
    dialog.dispatchEvent(cancel);
    if (!cancel.defaultPrevented) dialog.close();
  };

  /** The innermost dialog around `target` (itself or an ancestor) that is open as modal. */
  function innermostModal(target: EventTarget | null): HTMLDialogElement | null {
    let dialog = target instanceof Element ? target.closest("dialog") : null;
    while (dialog && !(modal.has(dialog) && dialog.hasAttribute("open"))) {
      dialog = dialog.parentElement?.closest("dialog") ?? null;
    }
    return dialog;
  }

  /** Has the dialog stopped being modal? Judged from the current state (attribute gone, not in
   *  the document) and from mutation records, which also show what is no longer visible in the
   *  state: the attribute was absent at some point (`oldValue === null` means it was absent
   *  before that change, e.g. removed and set again), or the dialog or an ancestor was removed
   *  from the document. Setting `open` again while present, and unrelated changes, do not count. */
  const lost = (dialog: HTMLDialogElement, records: MutationRecord[]) =>
    !dialog.isConnected ||
    !dialog.hasAttribute("open") ||
    records.some((record) =>
      record.type === "attributes"
        ? record.oldValue === null
        : [...record.removedNodes].some((node) => node === dialog || node.contains(dialog)),
    );

  const dropModal = (dialog: HTMLDialogElement) => {
    modal.get(dialog)?.disconnect();
    modal.delete(dialog);
    dialog.removeEventListener("keydown", onEscape);
  };

  /** True only if the dialog is genuinely modal right now; stale bookkeeping is dropped. */
  const isModal = (dialog: HTMLDialogElement): boolean => {
    const observer = modal.get(dialog);
    if (!observer) return false;
    const ended = lost(dialog, observer.takeRecords());
    if (ended) dropModal(dialog);
    return !ended;
  };

  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    if (this.hasAttribute("open")) {
      if (isModal(this)) return; // genuinely modal: a browser does nothing
      throw new DOMException("The dialog is already open (non-modal).", "InvalidStateError");
    }
    if (!this.isConnected) {
      throw new DOMException("The dialog is not connected to the document.", "InvalidStateError");
    }
    dropModal(this); // clear leftovers, e.g. after the `open` attribute was removed directly
    this.setAttribute("open", "");
    const observer = new MutationObserver((records) => {
      if (lost(this, records)) dropModal(this);
    });
    observer.observe(this, { attributes: true, attributeFilter: ["open"], attributeOldValue: true });
    observer.observe(this.ownerDocument, { childList: true, subtree: true });
    modal.set(this, observer);
    this.addEventListener("keydown", onEscape);
    this.querySelector<HTMLElement>(FOCUSABLE)?.focus();
  };

  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement, returnValue?: string) {
    if (!this.hasAttribute("open")) return;
    this.removeAttribute("open");
    dropModal(this);
    if (returnValue !== undefined) this.returnValue = returnValue;
    this.dispatchEvent(new Event("close"));
  };
}

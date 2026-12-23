import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

function Sample({ onClose }: { onClose: () => void }) {
  return (
    <dialog aria-label="Δοκιμή" onClose={onClose} data-testid="dialog">
      <input aria-label="Πεδίο" />
      <button type="button">Εντάξει</button>
    </dialog>
  );
}

describe("dialog shim (jsdom lacks showModal/close)", () => {
  it("showModal opens the dialog and focuses its first control", () => {
    render(<Sample onClose={() => {}} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    expect(dialog.open).toBe(false);

    dialog.showModal();

    expect(dialog.open).toBe(true);
    expect(screen.getByLabelText("Πεδίο")).toHaveFocus();
  });

  it("showModal on an already-modal dialog returns silently and changes nothing", () => {
    const onClose = vi.fn();
    render(<Sample onClose={onClose} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    dialog.showModal();

    expect(() => dialog.showModal()).not.toThrow();

    expect(dialog.open).toBe(true);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("showModal on a dialog that is open but not modal throws InvalidStateError", () => {
    render(<Sample onClose={() => {}} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    dialog.setAttribute("open", ""); // non-modal, as <dialog open> in markup or show()

    expect(() => dialog.showModal()).toThrow(
      expect.objectContaining({ name: "InvalidStateError" }),
    );
  });

  it("showModal on a dialog that is not connected to the document throws InvalidStateError", () => {
    const dialog = document.createElement("dialog");

    expect(() => dialog.showModal()).toThrow(expect.objectContaining({ name: "InvalidStateError" }));
    expect(dialog.open).toBe(false);
  });

  it("a dialog can be reopened as modal after close()", () => {
    render(<Sample onClose={() => {}} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    dialog.showModal();
    dialog.close();

    dialog.showModal();

    expect(dialog.open).toBe(true);
  });

  it("repeated open/close cycles: Escape fires cancel exactly once each time", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<Sample onClose={onClose} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    const onCancel = vi.fn();
    dialog.addEventListener("cancel", onCancel);

    for (let cycle = 1; cycle <= 4; cycle += 1) {
      dialog.showModal();
      await user.keyboard("{Escape}");
      expect(dialog.open).toBe(false);
      expect(onCancel).toHaveBeenCalledTimes(cycle); // exactly one more cancel per Escape
      expect(onClose).toHaveBeenCalledTimes(cycle);
    }
  });

  it("Escape on a closed dialog does nothing", async () => {
    const user = userEvent.setup();
    render(<Sample onClose={() => {}} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    const onCancel = vi.fn();
    dialog.addEventListener("cancel", onCancel);
    dialog.showModal();
    dialog.close();

    dialog.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await user.keyboard("{Escape}");

    expect(onCancel).not.toHaveBeenCalled();
  });

  it("close closes it, sets returnValue and fires the close event once", () => {
    const onClose = vi.fn();
    render(<Sample onClose={onClose} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;
    dialog.showModal();

    dialog.close("done");
    dialog.close("again"); // already closed: no second event

    expect(dialog.open).toBe(false);
    expect(dialog.returnValue).toBe("done");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("Escape fires cancel and then closes, unless cancel is prevented", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<Sample onClose={onClose} />);
    const dialog = screen.getByTestId("dialog") as HTMLDialogElement;

    dialog.showModal();
    await user.keyboard("{Escape}");
    expect(dialog.open).toBe(false);
    expect(onClose).toHaveBeenCalledTimes(1);

    dialog.addEventListener("cancel", (event) => event.preventDefault(), { once: true });
    dialog.showModal();
    await user.keyboard("{Escape}");
    expect(dialog.open).toBe(true);
  });
});

// Modal-state drift (L3). These dialogs are built by hand and attached to document.body, because
// the tests detach, move and re-attach them, which would confuse a React-owned tree.
describe("dialog shim: modal state follows the dialog, not just the shim's bookkeeping", () => {
  const created: HTMLDialogElement[] = [];

  function makeDialog(markup = '<input aria-label="Πεδίο" />'): HTMLDialogElement {
    const dialog = document.createElement("dialog");
    dialog.innerHTML = markup;
    document.body.appendChild(dialog);
    created.push(dialog);
    return dialog;
  }

  afterEach(() => {
    for (const dialog of created.splice(0)) dialog.remove();
  });

  const invalidState = () => expect.objectContaining({ name: "InvalidStateError" });
  const macrotask = () => new Promise((resolve) => setTimeout(resolve, 0));

  it("genuinely modal stays silent, also after unrelated DOM changes", () => {
    const dialog = makeDialog();
    dialog.showModal();

    const sibling = document.createElement("div");
    document.body.appendChild(sibling); // an unrelated addition
    sibling.remove(); // and an unrelated removal
    dialog.querySelector("input")!.setAttribute("data-x", "1"); // other attributes do not matter

    expect(() => dialog.showModal()).not.toThrow();
    expect(dialog.open).toBe(true);
  });

  it("open attribute removed directly: the dialog can be opened modally again, with one Escape listener", async () => {
    const user = userEvent.setup();
    const dialog = makeDialog();
    const onCancel = vi.fn();
    dialog.addEventListener("cancel", onCancel);
    dialog.showModal();
    dialog.removeAttribute("open"); // not through close(): no close event, state left behind

    expect(() => dialog.showModal()).not.toThrow();
    expect(dialog.open).toBe(true);

    await user.keyboard("{Escape}");
    expect(dialog.open).toBe(false);
    expect(onCancel).toHaveBeenCalledTimes(1); // no stale listener from the first opening
  });

  it("open attribute removed and set again by hand (now non-modal): showModal throws", () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.removeAttribute("open");
    dialog.setAttribute("open", ""); // what <dialog open> or a manual `dialog.open = true` leaves

    expect(() => dialog.showModal()).toThrow(invalidState());
  });

  it("the same, when the observer callback has already run", async () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.removeAttribute("open");
    dialog.setAttribute("open", "");
    await macrotask(); // the asynchronous cleanup path

    expect(() => dialog.showModal()).toThrow(invalidState());
  });

  it("detached while modal: showModal throws, it does not silently succeed", () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.remove();

    // the `open` attribute is still there, but the dialog is no longer modal (and not connected)
    expect(dialog.hasAttribute("open")).toBe(true);
    expect(() => dialog.showModal()).toThrow(invalidState());
  });

  it("detached and re-attached before the next call (nothing in between): showModal throws", () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.remove();
    document.body.appendChild(dialog);

    expect(() => dialog.showModal()).toThrow(invalidState());
  });

  it("detached and re-attached, after the asynchronous cleanup has run: showModal throws", async () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.remove();
    await macrotask();
    document.body.appendChild(dialog);

    expect(() => dialog.showModal()).toThrow(invalidState());
  });

  it("an ancestor removed and put back also ends modality", () => {
    const wrapper = document.createElement("div");
    document.body.appendChild(wrapper);
    const dialog = document.createElement("dialog");
    wrapper.appendChild(dialog);
    created.push(dialog);
    dialog.showModal();

    wrapper.remove();
    document.body.appendChild(wrapper);

    expect(() => dialog.showModal()).toThrow(invalidState());
    wrapper.remove();
  });

  it("a dialog moved within the document ends modality", () => {
    const dialog = makeDialog();
    const target = document.createElement("div");
    document.body.appendChild(target);
    dialog.showModal();

    target.appendChild(dialog); // move

    expect(() => dialog.showModal()).toThrow(invalidState());
    target.remove();
  });

  it("detached, open attribute removed, re-attached: it opens modally again", () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.remove();
    dialog.removeAttribute("open");
    document.body.appendChild(dialog);

    expect(() => dialog.showModal()).not.toThrow();
    expect(dialog.open).toBe(true);
  });

  it("close() after drift is harmless, and a later showModal() works", () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.remove();
    document.body.appendChild(dialog);

    dialog.close(); // `open` is still set, so this closes it
    expect(dialog.open).toBe(false);
    expect(() => dialog.showModal()).not.toThrow();
    expect(dialog.open).toBe(true);
  });

  // N1: setting `open` again while it is present is not a removal; browsers keep the dialog modal.
  it("setAttribute('open') again on a modal dialog keeps it modal, also after the async cleanup", async () => {
    const user = userEvent.setup();
    const dialog = makeDialog();
    const onCancel = vi.fn();
    dialog.addEventListener("cancel", onCancel);
    dialog.showModal();

    dialog.setAttribute("open", "");
    expect(() => dialog.showModal()).not.toThrow(); // read through takeRecords()
    dialog.setAttribute("open", "");
    await macrotask(); // the observer callback has run
    expect(() => dialog.showModal()).not.toThrow();
    expect(dialog.open).toBe(true);

    await user.keyboard("{Escape}"); // still exactly one working Escape listener
    expect(dialog.open).toBe(false);
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("dialog.open = true on a modal dialog keeps it modal, also after the async cleanup", async () => {
    const dialog = makeDialog();
    dialog.showModal();

    dialog.open = true;
    expect(() => dialog.showModal()).not.toThrow();
    dialog.open = true;
    await macrotask();
    expect(() => dialog.showModal()).not.toThrow();
    expect(dialog.open).toBe(true);
  });

  it("a redundant set followed by a real removal and re-adding still ends modality", () => {
    const dialog = makeDialog();
    dialog.showModal();
    dialog.setAttribute("open", ""); // redundant
    dialog.removeAttribute("open"); // real removal
    dialog.setAttribute("open", ""); // back by hand: now non-modal

    expect(() => dialog.showModal()).toThrow(invalidState());
  });

  it("open attribute removed: the asynchronous cleanup also ends modality, and reopening works once", async () => {
    const user = userEvent.setup();
    const dialog = makeDialog();
    const onCancel = vi.fn();
    dialog.addEventListener("cancel", onCancel);
    dialog.showModal();
    dialog.removeAttribute("open");
    await macrotask();

    expect(() => dialog.showModal()).not.toThrow();
    await user.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  // N3: one Escape closes only the innermost modal dialog.
  function makeNested() {
    const outer = makeDialog("<button>Εξωτερικό</button>");
    const inner = document.createElement("dialog");
    inner.innerHTML = '<input aria-label="Εσωτερικό" />';
    outer.appendChild(inner);
    const cancels = { outer: vi.fn(), inner: vi.fn() };
    outer.addEventListener("cancel", cancels.outer);
    inner.addEventListener("cancel", cancels.inner);
    outer.showModal();
    inner.showModal(); // focuses the inner input
    return { outer, inner, cancels };
  }

  it("nested modals: Escape closes only the inner one; the outer stays open and modal", async () => {
    const user = userEvent.setup();
    const { outer, inner, cancels } = makeNested();

    await user.keyboard("{Escape}");

    expect(inner.open).toBe(false);
    expect(cancels.inner).toHaveBeenCalledTimes(1);
    expect(outer.open).toBe(true);
    expect(cancels.outer).not.toHaveBeenCalled();
    // the outer dialog is still genuinely modal: showModal() is silent, not an error
    expect(() => outer.showModal()).not.toThrow();
    expect(outer.open).toBe(true);
  });

  it("nested modals: after the inner one closed, the next Escape from the outer one closes it, once", async () => {
    const user = userEvent.setup();
    const { outer, inner, cancels } = makeNested();
    await user.keyboard("{Escape}");
    expect(inner.open).toBe(false);

    outer.querySelector("button")!.focus();
    await user.keyboard("{Escape}");

    expect(outer.open).toBe(false);
    expect(cancels.outer).toHaveBeenCalledTimes(1);
    expect(cancels.inner).toHaveBeenCalledTimes(1);
  });

  it("nested modals: a prevented cancel on the inner dialog stops the whole Escape", async () => {
    const user = userEvent.setup();
    const { outer, inner, cancels } = makeNested();
    inner.addEventListener("cancel", (event) => event.preventDefault());

    await user.keyboard("{Escape}");

    expect(inner.open).toBe(true);
    expect(outer.open).toBe(true);
    expect(cancels.outer).not.toHaveBeenCalled();
  });

  it("nested modals: the inner dialog can be reopened and closed again alone", async () => {
    const user = userEvent.setup();
    const { outer, inner, cancels } = makeNested();
    await user.keyboard("{Escape}");

    inner.showModal();
    await user.keyboard("{Escape}");

    expect(inner.open).toBe(false);
    expect(outer.open).toBe(true);
    expect(cancels.inner).toHaveBeenCalledTimes(2);
    expect(cancels.outer).not.toHaveBeenCalled();
  });

  it("focus: a disabled first control gets the focus() call, so nothing is focused (documented limit)", () => {
    const dialog = makeDialog('<button disabled>Α</button><input aria-label="Πεδίο" />');
    dialog.showModal();

    // the shim does not skip to the next control; jsdom's focus() on a disabled button is a no-op
    expect(document.activeElement).toBe(document.body);
    expect(dialog.querySelector("input")).not.toHaveFocus();
  });
});

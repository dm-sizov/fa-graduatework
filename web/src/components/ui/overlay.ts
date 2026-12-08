const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

let bodyLockCount = 0;
let savedBodyOverflow = "";

export function lockBodyScroll(): () => void {
  if (bodyLockCount === 0) {
    savedBodyOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
  }
  bodyLockCount += 1;

  let released = false;
  return () => {
    if (released) {
      return;
    }
    released = true;
    bodyLockCount = Math.max(0, bodyLockCount - 1);
    if (bodyLockCount === 0) {
      document.body.style.overflow = savedBodyOverflow;
    }
  };
}

interface EscapeEntry {
  id: number;
  handler: () => void;
}

let nextEscapeId = 1;
const escapeStack: EscapeEntry[] = [];

function handleGlobalEscape(event: KeyboardEvent): void {
  if (event.key !== "Escape") {
    return;
  }
  const top = escapeStack[escapeStack.length - 1];
  if (top) {
    event.stopPropagation();
    top.handler();
  }
}

export function registerEscapeHandler(handler: () => void): () => void {
  const entry: EscapeEntry = { id: nextEscapeId++, handler };
  if (escapeStack.length === 0) {
    window.addEventListener("keydown", handleGlobalEscape);
  }
  escapeStack.push(entry);

  let removed = false;
  return () => {
    if (removed) {
      return;
    }
    removed = true;
    const idx = escapeStack.findIndex((item) => item.id === entry.id);
    if (idx !== -1) {
      escapeStack.splice(idx, 1);
    }
    if (escapeStack.length === 0) {
      window.removeEventListener("keydown", handleGlobalEscape);
    }
  };
}

function trapFocusOnTab(
  container: HTMLElement | null,
  event: KeyboardEvent,
): void {
  if (event.key !== "Tab" || !container) {
    return;
  }

  const focusables = Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((el) => el.getAttribute("aria-hidden") !== "true");

  if (focusables.length === 0) {
    event.preventDefault();
    container.focus();
    return;
  }

  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  if (!first || !last) {
    return;
  }

  const active = document.activeElement;
  if (event.shiftKey) {
    if (
      active === first ||
      active === container ||
      !container.contains(active)
    ) {
      event.preventDefault();
      last.focus();
    }
    return;
  }

  if (active === last || !container.contains(active)) {
    event.preventDefault();
    first.focus();
  }
}

interface FocusTrapEntry {
  id: number;
  getContainer: () => HTMLElement | null;
}

let nextFocusTrapId = 1;
const focusTrapStack: FocusTrapEntry[] = [];

function handleGlobalTab(event: KeyboardEvent): void {
  if (event.key !== "Tab") {
    return;
  }
  const top = focusTrapStack[focusTrapStack.length - 1];
  if (top) {
    trapFocusOnTab(top.getContainer(), event);
  }
}

export function registerFocusTrap(
  getContainer: () => HTMLElement | null,
): () => void {
  const entry: FocusTrapEntry = { id: nextFocusTrapId++, getContainer };
  if (focusTrapStack.length === 0) {
    window.addEventListener("keydown", handleGlobalTab);
  }
  focusTrapStack.push(entry);

  let removed = false;
  return () => {
    if (removed) {
      return;
    }
    removed = true;
    const idx = focusTrapStack.findIndex((item) => item.id === entry.id);
    if (idx !== -1) {
      focusTrapStack.splice(idx, 1);
    }
    if (focusTrapStack.length === 0) {
      window.removeEventListener("keydown", handleGlobalTab);
    }
  };
}

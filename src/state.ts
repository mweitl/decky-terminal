import { Navigation } from "@decky/ui";

// Shared between the side panel, the terminal page and the bell listener.
let lastOpenedTerminalId: string | null = null;
let focusedTerminalId: string | null = null;
let focusedDocument: Document | null = null;

export const terminalPath = (id: string) => "/terminals/" + id;

export function openTerminal(id: string) {
  lastOpenedTerminalId = id;
  Navigation.CloseSideMenus();
  Navigation.Navigate(terminalPath(id));
}

export function getLastOpenedTerminal(): string | null {
  return lastOpenedTerminalId;
}

// Plugin code runs in Steam's SharedJSContext, the terminal is drawn in the
// Game Mode window: focus has to be checked on the terminal's own document.
export function setFocusedTerminal(id: string | null, doc: Document | null = null) {
  focusedTerminalId = id;
  focusedDocument = id ? doc : null;
}

// true while the user is typing in this terminal (not when a game is in front)
export function isTerminalFocused(id: string): boolean {
  return focusedTerminalId === id && (focusedDocument?.hasFocus() ?? false);
}

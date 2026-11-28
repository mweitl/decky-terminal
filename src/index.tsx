import {
  definePlugin,
  staticClasses,
} from "@decky/ui";
import { addEventListener, call, removeEventListener, toaster } from "@decky/api";
import { FaTerminal } from "react-icons/fa";
import { registerRoutes, unregisterRoutes } from "./routes";
import SidePanel from "./panel";
import { isTerminalFocused, openTerminal } from "./state";

const PLUGIN_TITLE = "Decky Terminal (mweitl)";

// A terminal bell (e.g. Claude Code waiting for input) while the user is elsewhere.
// The event carries only the id (Decky logs event arguments); the title comes
// from a call result, which Decky logs only as [object Object].
const onTerminalBell = async (id: string) => {
  if (isTerminalFocused(id)) {
    return;
  }

  let title = "";
  try {
    const terminal = await call<[string], { title?: string } | null>("get_terminal", id);
    title = terminal?.title ?? "";
  } catch (e) {
    console.error("get_terminal failed", e);
  }

  toaster.toast({
    title: title.trim() || "Terminal",
    body: "Needs your attention",
    icon: <FaTerminal />,
    duration: 8000,
    playSound: true,
    onClick: () => openTerminal(id),
  });
};

export default definePlugin(() => {
  registerRoutes();
  addEventListener<[string]>("terminal_bell", onTerminalBell);

  return {
    name: PLUGIN_TITLE,
    title: <div className={staticClasses.Title}>{PLUGIN_TITLE}</div>,
    content: <SidePanel />,
    icon: <FaTerminal />,
    onDismount() {
      removeEventListener("terminal_bell", onTerminalBell);
      unregisterRoutes();
    },
  };
});

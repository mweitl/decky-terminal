import {
  definePlugin,
  staticClasses,
} from "@decky/ui";
import { addEventListener, removeEventListener, toaster } from "@decky/api";
import { FaTerminal } from "react-icons/fa";
import { registerRoutes, unregisterRoutes } from "./routes";
import SidePanel from "./panel";
import { isTerminalFocused, openTerminal } from "./state";

const PLUGIN_TITLE = "Decky Terminal (mweitl)";

// A terminal bell (e.g. Claude Code waiting for input) while the user is elsewhere
const onTerminalBell = (id: string, title: string) => {
  if (isTerminalFocused(id)) {
    return;
  }

  toaster.toast({
    title: title?.trim() || "Terminal",
    body: "Needs your attention",
    icon: <FaTerminal />,
    duration: 8000,
    playSound: true,
    onClick: () => openTerminal(id),
  });
};

export default definePlugin(() => {
  registerRoutes();
  addEventListener<[string, string]>("terminal_bell", onTerminalBell);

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

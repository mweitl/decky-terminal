# Decky Terminal (mweitl fork)

A fork of [Alex4386/decky-terminal](https://github.com/Alex4386/decky-terminal), tuned for running AI CLIs such as **Claude Code** in Game Mode.

## What is different

- **Persistent sessions:** every terminal runs in a private, invisible tmux server (socket `decky-terminal`).
  Your shell and anything in it keep running when you close the terminal page, start a game, switch to
  Desktop Mode or when Decky restarts. Only a reboot ends them. Without tmux it falls back to a plain shell.
- **Attach from Desktop Mode:** `tmux -L decky-terminal ls` and `tmux -L decky-terminal attach -t dt-<id>`.
- **Notifications:** a terminal bell from a terminal you are not looking at shows a Steam toast; clicking it
  opens that terminal. In Claude Code set `/config` -> Notifications -> "Terminal bell".
- **Login shell with a clean environment:** starts your login shell (`bash -l` on SteamOS), so `~/.local/bin`
  (e.g. `claude`) is on `PATH`, with UTF-8 locale and truecolor.
- **Physical keyboard:** Game Mode normally turns keys into controller buttons (arrows -> D-pad,
  Esc -> back, F1/F2 -> menus). Inside the terminal all keys go to the shell instead; Ctrl+1 (Steam menu)
  and Ctrl+2 (Quick Access) still work. Shift+Enter sends Meta+Enter (new line in Claude Code).
- **Updates keep sessions:** Decky runs the uninstall hook before every update, so sessions are only
  ended if the plugin directory is still gone a minute later (a real uninstall).
- **Private I/O channel:** Decky logs every plugin call argument and event verbatim into
  `~/.local/share/Steam/logs/webhelper_js.txt`. Keystrokes and terminal output therefore go over a
  WebSocket on 127.0.0.1 instead, authenticated with a per-start secret sent as the WebSocket
  subprotocol. Only control calls and terminal ids pass through Decky.
- **Mouse wheel:** handled by the plugin itself, so scrolling works in tmux history and in apps with
  mouse support such as Claude Code's fullscreen view.
- **Fixes:** UTF-8 characters split across reads no longer drop output; window resizing; Esc soft key;
  terminal titles (OSC 0/2); `useParams` crash on newer Steam builds (upstream #24); the plugin no longer
  logs keystrokes or output to the console.

## Build

SteamOS has no Node.js; use the official tarball, then:

```sh
npx pnpm@9 install
npx pnpm@9 build-zip      # -> out/decky-terminal-mweitl.zip
python3 -m unittest discover -s tests -v
```

Install the ZIP via Decky -> Settings -> Developer -> Install Plugin from ZIP File.

---

![Banner](https://github.com/user-attachments/assets/bfe5fa56-0f64-4f16-beb8-e6a46b9c18bd)

<!--
<p align="center"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fplugins.deckbrew.xyz%2Fplugins&query=%24%5B%3F(%40.name%20%3D%3D%20'Decky%20Terminal')%5D.downloads&suffix=%20installs&label=decky&color=3ea6a3" /></p>
-->

## What is this?
Decky Terminal is a terminal emulator plugin for Decky Loader, that allows you to run command line applications while in the game mode, without exiting to KDE or equivalent desktop environment (on non-SteamOS).  
It is a simple terminal emulator based on [xterm.js](https://xtermjs.org/) and [React](https://reactjs.org/) that runs on top of Decky Loader., allowing you to run some quick command line applications.

### Use cases
Here are some use cases that you can do with Decky Terminal:
* Quickly run some command-line application in game-mode
* Show off your `"31337"` Linux command line skills to public on the go 
* Edit simple file with vim/emacs without exiting to KDE jumping all the hoops  
  <sup>(GNU/Emacs installed seperately)</sup>
* Use it as your dumb terminal for your ssh  
  <sup>(phone hotspot data plan sold seperately)</sup>
* Manage your network infrastructure with GNU/Screen   
  <sup>(GNU/Screen installed seperately, RS232 to USB converter sold seperately)</sup>
* [Decide NPC's fate](https://www.youtube.com/watch?v=cLT465WM8uw)
* [Play BadApple](https://www.youtube.com/watch?v=pSygAG933Yw)
* [Fix broken IME inputs](https://gall.dcinside.com/mgallery/board/view/?id=umpc&no=65008)

## Build Instructions
See [BUILD.md](./BUILD.md) for detailed build instructions.


## License
Distributed under BSD-3-Clause License  
(`./src/common/xterm_css.tsx` is exempt from BSD-3-Clause License and distributed under MIT License)


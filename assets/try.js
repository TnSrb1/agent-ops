// try.html: boots a Linux kernel (unkernel, WebAssembly) in this tab and wires a terminal to it.
// Everything is fetched from this origin, and only after "Start". No telemetry, no storage.
"use strict";

const $ = (id) => document.getElementById(id);
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const MEM_MIB = 384;
const DEMO = "/work/demo";

const startBtn = $("try-start");
const stopBtn = $("try-stop");
const statusEl = $("try-status");
const bar = $("try-bar");
const lab = $("try-lab");
const rec = $("try-rec");

function say(text) {
  statusEl.textContent = text;
}

function progress(done, total) {
  bar.hidden = false;
  bar.max = total;
  bar.value = done;
}

// JSPI (WebAssembly.promising) is what lets the kernel sleep inside a syscall. Without it the kernel cannot run.
function jspiPresent() {
  return typeof WebAssembly === "object" && typeof WebAssembly.promising === "function";
}

function unsupported(why) {
  startBtn.disabled = true;
  $("try-why").textContent = why;
  $("try-nosupport").hidden = false;
  rec.open = true;
  say("");
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = src;
    s.onload = resolve;
    s.onerror = () => reject(new Error("could not load " + src));
    document.head.appendChild(s);
  });
}

async function getBytes(url) {
  const r = await fetch(url);
  if (!r.ok) {
    throw new Error(url + ": HTTP " + r.status);
  }
  return new Uint8Array(await r.arrayBuffer());
}

// the terminal: xterm.js on the page, a shell on a pty in the guest
function openTerminal(sh) {
  const term = new window.Terminal({
    cursorBlink: !reduced,
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
    fontSize: 14,
    scrollback: 2000,
    smoothScrollDuration: 0,
    theme: { background: "#0d1117", foreground: "#e6e6e3" },
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("try-term"));
  fit.fit();
  sh.resize(term.cols, term.rows);

  const enc = new TextEncoder();
  term.onData((d) => { sh.write(enc.encode(d)); });
  term.onResize(({ cols, rows }) => { sh.resize(cols, rows); });
  window.addEventListener("resize", () => fit.fit());

  // keyboard users must be able to leave: Esc, then Tab (Shift+Tab goes back)
  let escAt = 0;
  term.attachCustomKeyEventHandler((e) => {
    if (e.type !== "keydown") { return true; }
    if (e.key === "Escape") { escAt = e.timeStamp; return true; }
    if (e.key === "Tab" && e.timeStamp - escAt < 1500) {
      escAt = 0;
      return false; // not sent to the shell: the browser's own Tab moves focus on
    }
    return true;
  });

  (async () => {
    const reader = sh.output.getReader();
    for (;;) {
      const { value, done } = await reader.read();
      if (done) { break; }
      term.write(value);
    }
    term.write("\r\n[session ended]\r\n");
  })();
  return term;
}

// a click on a suggestion: clear the line, type the command, press Enter
function wireCommands(sh, term) {
  lab.querySelectorAll("[data-cmd]").forEach((b) => {
    b.addEventListener("click", () => {
      sh.write("\x15" + b.getAttribute("data-cmd") + "\r");
      term.focus();
    });
  });
}

async function run() {
  const t0 = performance.now();
  startBtn.disabled = true;
  try {
    say("Loading the kernel script…");
    const [{ createKernel, checkSupport }, bundle] = await Promise.all([
      import("../vendor/unkernel/web.mjs"),
      fetch("assets/try-bundle.json").then((r) => r.json()),
      loadScript("vendor/xterm/xterm.js"),
      loadScript("vendor/xterm-addon-fit/addon-fit.js"),
    ]);
    const sup = await checkSupport();
    if (!sup.ok) {
      unsupported("Missing: " + sup.problems.join("; ") + ".");
      return;
    }

    say("Downloading the Python and git packages…");
    const tree = {};
    let got = 0;
    const apkTree = {};
    await Promise.all(bundle.apks.map(async (name) => {
      apkTree[name] = await getBytes("vendor/apk/" + name);
      got += 1;
      progress(got, bundle.apks.length);
    }));

    for (const [path, text] of Object.entries(bundle.files)) {
      const parts = path.split("/");
      let dir = tree;
      parts.slice(0, -1).forEach((p) => { dir = dir[p] = dir[p] || {}; });
      dir[parts[parts.length - 1]] = text;
    }

    say("Booting Linux (downloading the kernel, 12 MB, and the Alpine image, 4 MB)…");
    bar.hidden = true;
    const vm = await createKernel({
      distro: new URL("../vendor/alpine/alpine.erofs", import.meta.url).href,
      memoryMiB: MEM_MIB,
      mounts: {
        "/mnt/ao": { fs: tree, readOnly: true },
        "/mnt/apk": { fs: apkTree, readOnly: true },
      },
    });

    say("Installing Python and git from the bundled packages (about 6 s)…");
    const inst = await vm.exec(
      "sh",
      ["-c", "apk add --allow-untrusted --no-network --no-progress /mnt/apk/*.apk >/dev/null 2>&1 && mkdir -p /work && chown user /work"],
      { user: "root" },
    );
    if (inst.exitCode !== 0) {
      throw new Error("package install failed");
    }
    say("Building the demo repository…");
    const mk = await vm.exec("sh", ["/mnt/ao/demo/make_demo_repo.sh", DEMO]);
    if (mk.exitCode !== 0) {
      throw new Error("demo repository failed: " + mk.stderr);
    }

    const sh = await vm.spawn(undefined, undefined, {
      cols: 80,
      rows: 24,
      cwd: DEMO,
      env: { PYTHONDONTWRITEBYTECODE: "1", GIT_PAGER: "cat", PAGER: "cat" },
    });
    lab.hidden = false;
    const term = openTerminal(sh);
    wireCommands(sh, term);
    startBtn.hidden = true;
    stopBtn.hidden = false;
    stopBtn.addEventListener("click", async () => {
      stopBtn.disabled = true;
      await sh.write("\x15poweroff\r");
    });
    vm.exited.then(() => {
      say("The machine is off. Reload the page to start it again.");
      stopBtn.hidden = true;
    });
    const secs = ((performance.now() - t0) / 1000).toFixed(1);
    document.documentElement.setAttribute("data-try-ready-s", secs);
    say("Ready after " + secs + " s. Click a command, or type in the terminal.");
    term.focus();
  } catch (err) {
    startBtn.disabled = false;
    say("Could not start: " + (err && err.message ? err.message : String(err)));
    rec.open = true;
  }
}

if (!jspiPresent()) {
  unsupported("It lacks WebAssembly JSPI (promising), which the kernel needs.");
} else {
  startBtn.addEventListener("click", run);
}

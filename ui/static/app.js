/**
 * PRU Simulator Dashboard — WebSocket client
 */

"use strict";

// ---- State ----------------------------------------------------------------
let ws = null;
let prevRegisters = new Array(32).fill("0x00000000");
let currentCore = "pru0";
let devicePanelCore = "pru0";
let ssiPresets = {};
let running = false;
let runInterval = null;
let runPending = null;
let runSequence = 0;
let simRunning = false;
let simTimer = null;
let _flashTimer = null;
let clientBreakpoints = new Set();
let _lastSourceKey = '';
let captureStride = null;   // Signal Graph sample interval requested by the loaded example
let sharedExecution = {running:false, owner:false, mode:null};
let executionStartPending = null;
let executionReady = false;
let prevExecutionOwner = false;   // tracks last known owner state for transition detection
let lastAppliedCores = null;       // tracks last cores value passed to applyCoreSelection
let processorChanging = false;   // a processor switch (PUT /config/processor) is in flight

// ---- Core selection: execution membership is separate from inspection -------
let availableCores = [...PruCores.ORDER];
let savedCoreSelection = null;
try { savedCoreSelection = JSON.parse(localStorage.getItem('pru-cores-v1') || 'null'); } catch (_) {}
let coreSelection = PruCores.normalize(savedCoreSelection, availableCores);
currentCore = coreSelection.focus;
devicePanelCore = currentCore;
let multiCoreMode = coreSelection.used.length > 1;
const executionCores = () => coreSelection.used;
const coreStates = {};
const mcFreshRegs = () => new Array(32).fill("0x00000000");
const mcPrevRegs = Object.fromEntries(PruCores.ORDER.map(core => [core, mcFreshRegs()]));
const mcLastSourceKey = Object.fromEntries(PruCores.ORDER.map(core => [core, '']));
const mcBreakpoints = Object.fromEntries(PruCores.ORDER.map(core => [core, new Set()]));
let clockState = { mhz: 0, choices_mhz: [] };
let clockChanging = false;
let coresDeck = null;

// ---- Editor tab state ------------------------------------------------------
const editorWorkspaces = Object.fromEntries(PruCores.ORDER.map(core => [core,
  {tabs: [], activeTab: -1, project: null, draft: ''}]));
let editorCore = currentCore;
let editor = editorWorkspaces[editorCore];

// ---- Signal graph state ----------------------------------------------------

const GRAPH_GPO_COLORS = [
  '#4ec9b0','#9cdcfe','#ce9178','#d7ba7d','#b5cea8',
  '#73c991','#50b8a8','#4ec994','#9dcfe0','#7ecfc4',
  '#4db8a8','#66c19c','#5cc9bc','#8ed4b8','#6bc4a0',
  '#45b89c','#5dc9a0','#7ecfb0','#4cc4a4','#65b8a0',
];
const GRAPH_GPI_COLORS = [
  '#569cd6','#c586c0','#9b9bff','#7b99ee','#82aaff',
  '#89b8e0','#7fa8d0','#a080c0','#8090d0','#6880c8',
  '#7090d8','#6878c8','#7888d8','#8898e8','#7898d0',
  '#5878c8','#6888d8','#6898d8','#6888c0','#5868b8',
];
const GRAPH_MEM_COLORS = [
  '#c586c0','#dcdcaa','#4fc1ff','#f44747',
  '#d7ba7d','#b5cea8','#ce9178','#f48771',
];
const GRAPH_PERIF_COLORS = ['#ffb74d', '#ff8a65', '#ffd54f'];
// Muted same-hue variants: each perif clock lane pairs with its data lane.
const GRAPH_PERIF_CLK_COLORS = ['#c9924a', '#c97a5c', '#c9a84a'];
// Darkest of the three: out_en frames the data/clock pair it belongs to.
const GRAPH_PERIF_OE_COLORS = ['#8f6a36', '#8f5844', '#8f7736'];

const GRAPH_HEIGHT_STEPS = [80, 140, 200, 280, 400, 560, 720, 960, 1200];

const signalGraph = {
  recording: false,
  windowSize: 1024,
  buf: [],        // circular buffer array, length === windowSize
  head: 0,        // next write index
  fill: 0,        // number of valid samples (0..windowSize)
  memChannels: [], // [{addr, length, color, label}], up to 8
  heightIdx: 1,   // index into GRAPH_HEIGHT_STEPS (default 140px)
  memHeightIdx: 1, // separate height index for memory graph canvas
};

// ---- DOM references -------------------------------------------------------
const btnStep       = document.getElementById("btn-step");
const btnRun        = document.getElementById("btn-run");
const btnReset      = document.getElementById("btn-reset");
const btnHardReset  = document.getElementById("btn-hard-reset");
const btnLoad       = document.getElementById("btn-load");
const asmSource     = document.getElementById("asm-source");
const sourceList    = document.getElementById("source-list");
const regTbody      = document.getElementById("reg-tbody");
const regCarry      = document.getElementById("reg-carry");
// The focus panes are detached when their core is hidden; keep the references
// so a later render can attach them again.
const sourceFocusPane   = document.getElementById("source-focus-pane");
const registerFocusPane = document.getElementById("register-focus-pane");
const statusBadge   = document.getElementById("status-badge");
const wsStatus      = document.getElementById("ws-status");
const cntCycles     = document.getElementById("cnt-cycles");
const cntStalls     = document.getElementById("cnt-stalls");
const cntInstrs     = document.getElementById("cnt-instrs");
const cntIpc        = document.getElementById("cnt-ipc");
const cntPc         = document.getElementById("cnt-pc");

const btnSim          = document.getElementById("btn-sim");
const simIntervalInput = document.getElementById("sim-interval");
const btnSaveAsm      = document.getElementById("btn-save-asm");

const editorPanel     = document.getElementById("editor-panel");

const btnOpenProject  = document.getElementById("btn-open-project");

const btnConfig       = document.getElementById("btn-config");
const configModal     = document.getElementById("config-modal");
const configTextarea  = document.getElementById("config-textarea");
const iepClockSelect  = document.getElementById("iep-clock-select");
const configError     = document.getElementById("config-error");
const btnConfigSave   = document.getElementById("btn-config-save");
const btnConfigCancel = document.getElementById("btn-config-cancel");

// ---- Editor dirty tracking -----------------------------------------------
asmSource.addEventListener('input', () => {
  saveEditorDraft();
  const tab = editor.tabs[editor.activeTab];
  if (tab && !tab.dirty) { tab.dirty = true; renderTabs(); }
});

// ---- SPAD display --------------------------------------------------------

// Banks visible in register table columns (ordered for display)
// regStart: first register index that has SPAD data
// count:    number of words in this bank
const SPAD_BANKS = [
  { key: "bank0", label: "BANK0",  regStart: 0, count: 30 },
  { key: "bank1", label: "BANK1",  regStart: 0, count: 30 },
  { key: "bank2", label: "BANK2",  regStart: 0, count: 30 },
  { key: "ipc",   label: "IPC_SP", regStart: 2, count: 8  },
];
let spadVisible = new Set();   // which bank keys are currently shown
let prevSpad = {};             // key -> Array(count) of hex strings for change detection

// Hide the toggle for a bank the target does not have (the state payload
// omits it, e.g. IPC_SP on ICSS-M) and drop it from the shown set.
function syncSpadBanks(spad) {
  if (!spad) return;
  for (const b of SPAD_BANKS) {
    const present = b.key in spad;
    document.querySelectorAll(`.spad-btn[data-bank="${b.key}"]`).forEach(btn => {
      btn.style.display = present ? "" : "none";
    });
    if (present) continue;
    if (spadVisible.delete(b.key)) buildRegTable();
    if (mcSpadVisible.delete(b.key)) buildMCRegTable("pru0");
  }
}

function initSpadState() {
  for (const b of SPAD_BANKS) {
    prevSpad[b.key] = new Array(b.count).fill("0x00000000");
  }
}

// ---- Tab management --------------------------------------------------------

function saveEditorDraft() {
  const tab = editor.tabs[editor.activeTab];
  if (tab) tab.content = asmSource.value;
  else editor.draft = asmSource.value;
}

function selectEditorCore(core) {
  if (!availableCores.includes(core)) return;
  saveEditorDraft();
  editorCore = core;
  editor = editorWorkspaces[core];
  asmSource.value = editor.tabs[editor.activeTab]?.content ?? editor.draft;
  renderTabs();
  syncEditorCoreSelect();
}

function syncEditorCoreSelect() {
  const select = document.getElementById('assembly-core-target');
  if (!availableCores.includes(editorCore)) selectEditorCore(availableCores[0]);
  const key = availableCores.join(',');
  if (select.dataset.cores !== key) {
    select.replaceChildren();
    for (const core of availableCores) {
      const option = document.createElement('option');
      option.value = core; option.textContent = core.toUpperCase();
      select.appendChild(option);
    }
    select.dataset.cores = key;
  }
  select.value = editorCore;
  select.style.setProperty('--core-color', `var(--core-${editorCore})`);
}

document.getElementById('assembly-core-target').addEventListener('change', event => {
  selectEditorCore(event.target.value);
});

function renderTabs() {
  const bar = document.getElementById('editor-tab-bar');
  if (!bar) return;
  bar.innerHTML = '';
  editor.tabs.forEach((tab, i) => {
    const name = tab.path.split('/').pop();
    const el = document.createElement('div');
    el.className = 'editor-tab' + (i === editor.activeTab ? ' active' : '');
    const label = document.createElement('span');
    label.className = 'tab-label';
    label.textContent = (i === editor.activeTab ? '▶ ' : '') + name + (tab.dirty ? '*' : '');
    const close = document.createElement('span');
    close.className = 'tab-close'; close.textContent = '×';
    close.title = `Close ${name} in the ${editorCore.toUpperCase()} editor`;
    close.addEventListener('click', e => { e.stopPropagation(); closeTab(i); });
    el.appendChild(label); el.appendChild(close);
    el.addEventListener('click', () => switchTab(i));
    bar.appendChild(el);
  });
}

function switchTab(i) {
  if (i === editor.activeTab) return;
  saveEditorDraft();
  editor.activeTab = i;
  asmSource.value = editor.tabs[i]?.content ?? editor.draft;
  renderTabs();
}

function closeTab(i) {
  const tab = editor.tabs[i];
  if (!tab) return;
  if (tab.dirty && !confirm(`Close ${tab.path.split('/').pop()} in ${editorCore.toUpperCase()} without saving?`)) return;
  saveEditorDraft();
  if (editor.project) {
    const project = editor.project.project;
    if (!editor.tabs.some((t, index) => index !== i && t.path.startsWith(project + '/'))) editor.project = null;
  }
  editor.tabs.splice(i, 1);
  if (i < editor.activeTab) editor.activeTab--;
  if (editor.activeTab >= editor.tabs.length) editor.activeTab = editor.tabs.length - 1;
  asmSource.value = editor.tabs[editor.activeTab]?.content ?? editor.draft;
  renderTabs();
}

function openFileAsTab(path, content, core = editorCore) {
  const workspace = editorWorkspaces[core];
  if (!workspace) return;
  if (workspace === editor) saveEditorDraft();
  const existing = workspace.tabs.findIndex(tab => tab.path === path);
  if (existing >= 0) workspace.activeTab = existing;
  else {
    workspace.tabs.push({path, content, dirty: false});
    workspace.activeTab = workspace.tabs.length - 1;
  }
  if (workspace === editor) {
    asmSource.value = workspace.tabs[workspace.activeTab].content;
    renderTabs();
  }
}

async function initEditorTabs() {
  const core = editorCore;
  const workspace = editor;
  let text = '';
  try {
    const res = await fetch('/source/program.asm');
    if (res.ok) text = await res.text();
  } catch (_) {}
  // A delayed initial fetch must not replace a file or draft the user opened.
  if (workspace.tabs.length || workspace.draft || (workspace === editor && asmSource.value)) return;
  openFileAsTab('program.asm', text, core);
}

// ---- Build static UI elements --------------------------------------------

function buildRegTable() {
  regTbody.innerHTML = "";
  // Header row for SPAD columns (if any visible)
  const visibleBanks = SPAD_BANKS.filter(b => spadVisible.has(b.key));
  if (visibleBanks.length > 0) {
    const hdrRow = document.createElement("tr");
    hdrRow.id = "spad-hdr-row";
    hdrRow.innerHTML = `<td></td><td></td>`;
    for (const bank of visibleBanks) {
      hdrRow.innerHTML += `<td class="spad-hdr">${bank.label}</td>`;
    }
    regTbody.appendChild(hdrRow);
  }

  for (let i = 0; i < 32; i++) {
    const tr = document.createElement("tr");
    tr.id = `reg-row-${i}`;
    let html = `<td class="reg-name">R${i}</td><td class="reg-val" id="reg-val-${i}">0x00000000</td>`;
    for (const bank of visibleBanks) {
      const wordIdx = i - bank.regStart;
      if (wordIdx >= 0 && wordIdx < bank.count) {
        html += `<td class="spad-val" id="spad-${bank.key}-${i}">0x00000000</td>`;
      } else {
        html += `<td class="spad-val empty">--</td>`;
      }
    }
    tr.innerHTML = html;
    const valCell = tr.querySelector(".reg-val");
    const regIndex = i;
    valCell.addEventListener("dblclick", () => editRegister(valCell, regIndex));
    regTbody.appendChild(tr);
  }
}

// XFR shift enable toggle
const btnXfrShift = document.getElementById("btn-xfr-shift");
btnXfrShift.addEventListener("click", () => {
  const nowEnabled = !btnXfrShift.classList.contains("active");
  sendAction({ action: "set_xfr_shift", core: currentCore, enabled: nowEnabled });
});

// Toggle a SPAD bank column on/off
document.querySelectorAll(".spad-btn[data-bank]").forEach(btn => {
  btn.addEventListener("click", () => {
    const key = btn.dataset.bank;
    if (spadVisible.has(key)) {
      spadVisible.delete(key);
      btn.classList.remove("active");
    } else {
      spadVisible.add(key);
      btn.classList.add("active");
    }
    buildRegTable();
    // Re-apply last known values so the rebuilt table isn't all zeros
    updateRegisters(prevRegisters, null);
  });
});

function buildPinGrid(container, count, cssClass, clickHandler, core) {
  container.innerHTML = "";
  for (let i = 0; i < count; i++) {
    const pin = document.createElement("div");
    pin.className = `pin ${cssClass}`;
    pin.id = `pin-${cssClass}-${core}-${i}`;
    pin.title = `${core.toUpperCase()} ${cssClass.toUpperCase()} ${i}`;
    pin.textContent = i;
    if (clickHandler) {
      pin.addEventListener("click", () => clickHandler(i, pin, core));
    }
    container.appendChild(pin);
  }
}

function initUI() {
  initSpadState();
  buildRegTable();
  renderIoBlocks();
  initLayout('sc');
  initCoresControl();
  initEditorTabs();
}

// ---- WebSocket setup ------------------------------------------------------

async function loadCoreChoices() {
  const response = await fetch("/cores");
  if (!response.ok) throw new Error(`Server returned ${response.status}`);
  const cores = await response.json();
  showAvailableCores(cores);
}

function connect() {
  wsStatus.textContent = "Connecting...";
  wsStatus.className = "";
  const url = `ws://${location.host}/ws`;
  ws = new WebSocket(url);

  ws.onopen = async () => {
    wsStatus.textContent = "Connected";
    wsStatus.className = "connected";
    try {
      await loadCoreChoices();
    } catch (e) {
      showErrors(["Could not load core choices: " + String(e)]);
    }
    const stateCores = new Set(multiCoreMode ? executionCores() : [currentCore]);
    // Every I/O block (PRU0, PRU1) needs its own core's state to paint its pins.
    for (const core of availableCores) if (core === 'pru0' || core === 'pru1') stateCores.add(core);
    for (const core of stateCores) sendAction({ action: "get_state", core });
    sendAction({ action: "device_discover" });
    sendAction({ action: "scenario_list" });
    sendAction({ action: "subscribe_capture", enabled: signalGraph.recording });
    refreshMemory();
    refreshMemory2();
    loadRegions();
  };

  ws.onclose = () => {
    wsStatus.textContent = "Disconnected";
    wsStatus.className = "error";
    runPending = null;
    executionStartPending = null;
    executionReady = false;
    sharedExecution = {running:false,owner:false,mode:null};
    stopRun(false); stopSim(false);
    updateCoresControl();
    // Check HTTP availability before another handshake. Failed WebSocket
    // attempts can add a browser-level delay shared by other tabs.
    setTimeout(reconnectWhenReady, 2000);
  };

  ws.onerror = () => {
    wsStatus.textContent = "Error";
    wsStatus.className = "error";
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "state") {
        maybeRefreshCtable();
        if (msg.processor) showProcessor(msg.processor);
        if (msg.available_cores) showAvailableCores(msg.available_cores);
        if (msg.execution) receiveExecution(msg.execution);
        if (msg.run_id === runPending) runPending = null;
        if (msg.iep) showIepClock(msg.iep);
        updateSsiDemo(msg.io?.ssi_demo || null);
        window.updateWorkspaceEvents?.(msg, multiCoreMode ? executionCores() : [currentCore]);
        if (msg.clocks) { clockState = msg.clocks; }
        updateCoreState(msg);
      } else if (msg.type === "execution") {
        receiveExecution(msg);
      } else if (msg.type === "capture") {
        graphHandleCapture(msg);
        drawGraph();
      } else if (msg.type === "memory") {
        if (msg.tag === "mem2") renderMemory2(msg);
        else if (msg.tag && msg.tag.startsWith("graph-")) { graphHandleMemory(msg); drawGraph(); }
        else renderMemory(msg);
      } else if (msg.type === "uart_inject_ok") {
        const st = document.getElementById("uart-inj-status");
        if (st) {
          st.textContent = "\u2713 Armed: " + msg.payload_len + " bytes \u00D7 " +
            msg.frames + " frame" + (msg.frames > 1 ? "s" : "") +
            " \u00B7 trigger cycle " + msg.trigger_cycle + " \u00B7 run to receive";
          st.style.color = "var(--green)";
          st.style.display = "";
        }
      } else if (msg.type === "device_profiles") {
        populateSsiPresets(msg.profiles);
        if (msg.processor) showProcessor(msg.processor);
      } else if (msg.type === "scenarios") {
        populateScenarios(msg.scenarios);
      } else if (msg.type === "scenario_loaded") {
        applyScenario(msg);
      } else if (msg.type === "perif_ok") {
        const st = document.getElementById("perif-lb-status");
        if (st) {
          st.textContent = "✓ Loopback ch" + msg.channel + " " +
            (msg.enabled ? "enabled" : "disabled");
          st.style.display = "";
        }
      } else if (msg.type === "error") {
        if (msg.reason === "pacing_incomplete" || msg.reason === "pacing_catchup_failed") {
          stopRun(); stopSim();
        }
        if (msg.tag && msg.tag.startsWith("graph-")) graphMarkChannelError(msg.tag);
        else if (msg.tag === "gpio") {
          const error = document.getElementById('gpio-drive-error');
          error.textContent = msg.errors.join('; ');
          error.hidden = false;
        }
        else if (msg.tag === "iep") {
          const error = document.getElementById('iep-clock-error');
          error.textContent = msg.errors.join('; ');
          error.hidden = false;
        }
        else if (msg.tag === "device") showDeviceError(msg.errors);
        else if (msg.tag === "scenario" || msg.tag === "ssi_demo") {
          showDeviceError(msg.errors);
          document.querySelector('[data-workspace-view="io"]')?.click();
          document.querySelector('[data-io-tab="devices"]')?.click();
        }
        else {
          showErrors(msg.errors);
        }
      }
    } catch (e) {
      console.error("Failed to parse message", e);
    }
  };
}

async function reconnectWhenReady() {
  if (ws && ws.readyState !== WebSocket.CLOSED) return;
  let available = false;
  try {
    const response = await fetch('/cores', {cache:'no-store'});
    available = response.ok;
  } catch (_) { /* The server may still be stopped. */ }
  if (ws && ws.readyState !== WebSocket.CLOSED) return;
  if (available) { connect(); return; }
  wsStatus.textContent = "Waiting for server";
  wsStatus.className = "error";
  setTimeout(reconnectWhenReady, 2000);
}

function sendAction(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(obj));
    return true;
  }
  return false;
}

function receiveExecution(state) {
  executionReady = true;
  // Only apply core selection when cores actually changed AND no step/run loop is active,
  // to prevent rebuilding the UI mid-step which kills the setInterval loop.
  const newCoresKey = JSON.stringify(state.cores);
  if (Array.isArray(state.cores) && newCoresKey !== lastAppliedCores && !simRunning && runPending === null) {
    lastAppliedCores = newCoresKey;
    applyCoreSelection({...coreSelection, used:state.cores}, true);
  }
  if (Object.hasOwn(state, 'scenario')) captureStride = state.scenario?.ui?.capture_stride || null;
  sharedExecution = state;
  if (executionStartPending !== null) {
    if (state.request_id !== executionStartPending) { updateCoresControl(); return; }
    executionStartPending = null;
  }
  // Only stop on a true owner->!owner transition; suppress spurious stops on every state push
  // where this tab was never the owner, which would kill the setInterval SIM step loop.
  if (prevExecutionOwner && (!state.running || !state.owner)) { stopRun(false); stopSim(false); }
  prevExecutionOwner = !!(state.running && state.owner);
  updateCoresControl();
}

// ---- UI update ------------------------------------------------------------

function updateUI(state, fromCache = false) {
  // Counters / header
  cntCycles.textContent   = state.cycles;
  cntStalls.textContent   = state.stall_cycles;
  cntInstrs.textContent   = state.instruction_count;
  cntIpc.textContent      = state.ipc.toFixed(3);
  cntPc.textContent       = state.pc;

  // Sync breakpoints from server
  if (state.breakpoints) clientBreakpoints = new Set(state.breakpoints);

  // XFR shift button state
  if (state.xfr_shift_en !== undefined) {
    btnXfrShift.classList.toggle("active", state.xfr_shift_en);
  }

  // MAC mode indicator
  if (state.mac) {
    document.getElementById("mac-mode-label").textContent = state.mac.mode ? "ACC" : "MPY";
    const carryEl = document.getElementById("mac-carry-label");
    carryEl.textContent = state.mac.acc_carry ? " CARRY" : "";
  }

  // CRC accelerator indicator
  if (state.crc) {
    document.getElementById("crc-mode-label").textContent = state.crc.mode;
    document.getElementById("crc-value-label").textContent = state.crc.value;
  }

  // Registers + SPAD
  updateRegisters(state.registers, state.carry);
  syncSpadBanks(state.spad);
  updateSpad(state.spad);

  // Source listing
  updateSource(state.instructions, state.pc, state.labels || {});

  // The I/O Pins blocks are painted per core by paintCoreState. SD, Peripheral
  // Interface, I2C and Devices follow the focus core: updateUI only runs for it.
  updateSDPanel(state.io);
  updatePerifPanel(state.io);
  updateI2CPanel(state.io);
  updateDevicePanel(state.io, state.core || currentCore);

  // Signal graph sample
  if (!fromCache) graphSample(state);
  drawGraph();

  if (!fromCache) memAutoOnStateChange();
}

function updateRegisters(regs, carry) {
  for (let i = 0; i < 32; i++) {
    const valEl = document.getElementById(`reg-val-${i}`);
    const rowEl = document.getElementById(`reg-row-${i}`);
    if (!valEl) continue;

    if (valEl.querySelector("input")) continue;

    const newVal = regs[i];
    valEl.textContent = newVal;

    if (newVal !== prevRegisters[i]) {
      rowEl.classList.add("changed");
    } else {
      rowEl.classList.remove("changed");
    }
  }
  prevRegisters = [...regs];
  if (carry !== null && carry !== undefined) {
    regCarry.textContent = carry ? "1" : "0";
  }
}

function updateSpad(spad) {
  if (!spad) return;
  for (const bank of SPAD_BANKS) {
    if (!spadVisible.has(bank.key)) continue;
    const words = spad[bank.key];
    if (!words) continue;
    for (let j = 0; j < bank.count; j++) {
      const regIdx = j + bank.regStart;
      const cell = document.getElementById(`spad-${bank.key}-${regIdx}`);
      if (!cell) continue;
      const newVal = words[j];
      cell.textContent = newVal;
      cell.classList.toggle("changed", newVal !== prevSpad[bank.key][j]);
    }
    prevSpad[bank.key] = [...words];
  }
}

// ---- Breakpoints bar -------------------------------------------------------
// Renders the chip list for a core's breakpoint set, independent of whether
// any of those addresses currently have a rendered source line (e.g. after a
// reload changed the instruction set) so a "stuck" breakpoint always has a
// visible way to remove it.
function renderBpBar(prefix, core, breakpoints) {
  const listEl = document.getElementById(`${prefix}bp-chip-list`);
  if (!listEl) return;
  listEl.innerHTML = "";
  const addrs = [...breakpoints].sort((a, b) => a - b);
  if (addrs.length === 0) {
    const empty = document.createElement("span");
    empty.className = "bp-empty";
    empty.textContent = "none";
    listEl.appendChild(empty);
    return;
  }
  addrs.forEach(addr => {
    const chip = document.createElement("span");
    chip.className = "bp-chip";
    const label = document.createElement("span");
    label.textContent = addr;
    const btn = document.createElement("button");
    btn.textContent = "×";
    btn.title = `Clear breakpoint at ${addr}`;
    btn.addEventListener("click", () => sendAction({ action: "remove_breakpoint", core, addr }));
    chip.appendChild(label);
    chip.appendChild(btn);
    listEl.appendChild(chip);
  });
}

function _parseBpAddr(text) {
  const v = text.trim();
  if (!v) return NaN;
  return v.toLowerCase().startsWith("0x") ? parseInt(v, 16) : parseInt(v, 10);
}

function wireBpBar(prefix, coreOf) {
  const input   = document.getElementById(`${prefix}bp-addr-input`);
  const addBtn  = document.getElementById(`${prefix}bp-add-btn`);
  const clrBtn  = document.getElementById(`${prefix}bp-clear-btn`);
  const doAdd = () => {
    const addr = _parseBpAddr(input.value);
    if (!isNaN(addr)) sendAction({ action: "toggle_breakpoint", core: coreOf(), addr });
    input.value = "";
  };
  if (addBtn) addBtn.addEventListener("click", doAdd);
  if (input) input.addEventListener("keydown", (e) => { if (e.key === "Enter") doAdd(); });
  if (clrBtn) clrBtn.addEventListener("click", () => sendAction({ action: "clear_breakpoints", core: coreOf() }));
}

function updateSource(instructions, pc, labels) {
  // Build addr -> [sorted label names] map
  const addrToLabels = {};
  for (const [name, addr] of Object.entries(labels)) {
    if (!addrToLabels[addr]) addrToLabels[addr] = [];
    addrToLabels[addr].push(name);
  }
  for (const addr of Object.keys(addrToLabels)) addrToLabels[addr].sort();

  // Rebuild when instruction set or label set changes
  const newKey = instructions.map(i => i.addr + ':' + i.text).join('|')
               + '|' + Object.entries(labels).sort().join('|');
  if (newKey !== _lastSourceKey) {
    _lastSourceKey = newKey;
    sourceList.innerHTML = "";

    instructions.forEach((instr) => {
      // Insert a label row for each label pointing to this address
      (addrToLabels[instr.addr] || []).forEach(name => {
        const lblLi = document.createElement("li");
        lblLi.className = "lbl-line";

        const dot = document.createElement("span");
        dot.className = "bp-dot";
        dot.textContent = "●";

        const src = document.createElement("span");
        src.className = "src";
        src.innerHTML = `<span class="hl-lbl">${escapeHtml(name)}:</span>`;

        lblLi.appendChild(dot);
        lblLi.appendChild(src);
        sourceList.appendChild(lblLi);
      });

      // Instruction row
      const li = document.createElement("li");
      li.id = `src-line-${instr.addr}`;

      const bpDot = document.createElement("span");
      bpDot.className = "bp-dot";
      bpDot.textContent = "●";

      const addrSpan = document.createElement("span");
      addrSpan.className = "addr";
      addrSpan.textContent = `${instr.addr}:`;

      const srcSpan = document.createElement("span");
      srcSpan.className = "src";
      srcSpan.innerHTML = highlightAsm(instr.text);

      li.appendChild(bpDot);
      li.appendChild(addrSpan);
      li.appendChild(srcSpan);
      sourceList.appendChild(li);
    });
  }

  // Update breakpoint markers (instruction lines only)
  sourceList.querySelectorAll("li[id^='src-line-']").forEach(li => {
    const addr = +li.id.slice(9);
    li.classList.toggle("has-bp", clientBreakpoints.has(addr));
  });

  // Update current-pc highlight
  document.querySelectorAll("#source-list li.current-pc").forEach(el => el.classList.remove("current-pc"));
  const currentLine = document.getElementById(`src-line-${pc}`);
  if (currentLine) {
    currentLine.classList.add("current-pc");
    currentLine.scrollIntoView({ block: "nearest", behavior: "auto" });
  }

  renderBpBar("", currentCore, clientBreakpoints);
}

// ---- I/O Pins: one block per PRU core ----------------------------------------
// Every block owns its pins, GP mux, loopback strip and drive controls, and
// addresses its own core. A state message repaints only the block of the core that
// sent it; coreStates[core] is the per-core cache used to repaint a rebuilt block.
const IO_PIN_COUNT = 20;
const IO_LOOPBACK_RANGES = ['3:0', '7:4', '11:8', '15:12', '19:16'];
const IO_MUX_OPTIONS = [['0', '0 — GPIO'], ['1', '1 — Peripheral Interface'], ['3', '3 — SD (Sigma-Delta)']];

function ioEl(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function ioSection(title, extraClass) {
  const section = ioEl('div', 'io-section' + (extraClass ? ` ${extraClass}` : ''));
  section.appendChild(ioEl('div', 'io-section-title', title));
  return section;
}

function buildGpioDirectionControls(container, core) {
  for (let pin = 0; pin < IO_PIN_COUNT; pin++) {
    const button = document.createElement('button');
    button.type = 'button';
    button.addEventListener('click', () => {
      document.getElementById('gpio-drive-error').hidden = true;
      sendAction({ action: 'set_gpio_drive_mask', core, pin });
    });
    container.appendChild(button);
  }
}

function buildIoBlock(core) {
  const block = ioEl('section', 'io-block');
  block.id = `io-block-${core}`;
  block.dataset.core = core;
  block.style.setProperty('--core-color', `var(--core-${core})`);
  block.appendChild(ioEl('div', 'io-block-title', core.toUpperCase()));

  const mux = ioEl('div', 'io-section io-mux-row');
  mux.appendChild(ioEl('span', 'io-mux-label', 'GP Mux (GPCFG):'));
  const select = ioEl('select', 'io-mux-sel');
  select.id = `io-mux-sel-${core}`;
  select.setAttribute('aria-label', `${core.toUpperCase()} GP Mux`);
  for (const [value, label] of IO_MUX_OPTIONS) {
    const option = ioEl('option', '', label);
    option.value = value;
    select.appendChild(option);
  }
  select.addEventListener('change', () => {
    sendAction({ action: 'gpcfg_write', core, mux_sel: parseInt(select.value, 10) || 0 });
  });
  mux.appendChild(select);
  const note = ioEl('span', 'io-mux-note');
  note.id = `io-mux-note-${core}`;
  mux.appendChild(note);
  block.appendChild(mux);

  const gpo = ioSection('GPO (R30) — Output');
  const gpoGrid = ioEl('div', 'pin-grid');
  buildPinGrid(gpoGrid, IO_PIN_COUNT, 'gpo', null, core);
  gpo.appendChild(gpoGrid);
  block.appendChild(gpo);

  const gpi = ioSection('GPI (R31) — Input (click to toggle)');
  const gpiGrid = ioEl('div', 'pin-grid');
  buildPinGrid(gpiGrid, IO_PIN_COUNT, 'gpi', handleGpiClick, core);
  gpi.appendChild(gpiGrid);
  block.appendChild(gpi);

  const loopback = ioSection('Loopback (GPO[n] → GPI[n])', 'io-settings');
  const strip = ioEl('div', 'lb-strip');
  strip.id = `loopback-strip-${core}`;
  IO_LOOPBACK_RANGES.forEach((range, group) => {
    const button = ioEl('button', 'lb-btn', range);
    button.type = 'button';
    button.dataset.group = String(group);
    button.dataset.core = core;
    button.title = `Loop GPO[${range}] back to GPI[${range}]`;
    button.addEventListener('click', () => onLoopbackToggle(button));
    strip.appendChild(button);
  });
  loopback.appendChild(strip);
  block.appendChild(loopback);

  const drive = ioSection('GPIO output enable — Drive / Release', 'io-settings');
  const controls = ioEl('div', 'gpio-drive-controls');
  controls.id = `gpio-drive-controls-${core}`;
  controls.setAttribute('role', 'group');
  controls.setAttribute('aria-label', `${core.toUpperCase()} GPIO output enable`);
  buildGpioDirectionControls(controls, core);
  paintGpioDirections(controls, 0, core);  // labels before the first state arrives
  drive.appendChild(controls);
  block.appendChild(drive);
  return block;
}

// Only PRU0 and PRU1 have a block here; the RTU and TX_PRU cores never get one.
function renderIoBlocks() {
  const host = document.getElementById('io-blocks');
  if (!host) return;
  const cores = availableCores.filter(core => core === 'pru0' || core === 'pru1');
  const key = cores.join(',');
  if (host.dataset.cores === key) return;
  host.dataset.cores = key;
  host.replaceChildren(...cores.map(buildIoBlock));
  for (const core of cores) if (coreStates[core]) updatePins(coreStates[core].io, core);
}

function updateGpioDirections(io, core) {
  const container = document.getElementById(`gpio-drive-controls-${core}`);
  if (container) paintGpioDirections(container, io.gpo_drive_mask || 0, core);
}

function paintGpioDirections(container, mask, core) {
  container.dataset.mask = String(mask);
  [...container.children].forEach((button, pin) => {
    const driving = !!(mask & (1 << pin));
    button.textContent = `${pin}: ${driving ? 'Drive' : 'Release'}`;
    button.setAttribute('aria-pressed', String(driving));
    button.setAttribute('aria-label', `${core.toUpperCase()} GPIO ${pin}: ${driving ? 'driving; release pin' : 'released; drive pin'}`);
  });
}

// Keep one block's GP-mux selector in sync (unless the user is interacting with it).
function updateIoMux(io, core) {
  const select = document.getElementById(`io-mux-sel-${core}`);
  const note = document.getElementById(`io-mux-note-${core}`);
  if (select && document.activeElement !== select) {
    select.value = io.mux_sel != null ? String(io.mux_sel) : '0';
  }
  if (note) {
    note.textContent = io.mode === 'gpio' ? 'mode: gpio'
      : `mode: ${io.mode} (controls in I/O & Devices › Peripherals)`;
  }
}

// The PWM pads belong to the ICSSG, so any core's incoming state can repaint them.
// Cached states are never replayed here: their pad levels may be older.
function updatePwmPads(io) {
  const pwmBox = document.getElementById("pwm-pads");
  if (!pwmBox) return;
  const pwm = io.pwm_pins || [];
  pwmBox.style.display = pwm.length ? "" : "none";
  const row = document.getElementById("pwm-pads-row");
  if (row) {
    row.textContent = pwm.map((v, i) => `${Math.floor(i / 6)}.${Math.floor((i % 6) / 2)}${i % 2 ? "N" : "P"}=${v === null ? "Z" : v}`).join("  ");
  }
}

// Paint the block of `core` from that core's own state; other blocks are untouched.
function updatePins(io, core) {
  if (!io || !document.getElementById(`io-block-${core}`)) return;
  updateGpioDirections(io, core);
  syncGpioLoopback(io, core);
  updateIoMux(io, core);

  (io.gpo_pins || []).forEach((val, i) => {
    const pin = document.getElementById(`pin-gpo-${core}-${i}`);
    if (pin) {
      pin.classList.toggle("high", !!val);
    }
  });

  (io.gpi_pins || []).forEach((val, i) => {
    const pin = document.getElementById(`pin-gpi-${core}-${i}`);
    if (pin) {
      pin.classList.toggle("high", !!val);
    }
  });
}

// ---- SD Interface rendering ----

const _ACC_SEL_NAMES = ['sinc3', 'sinc2', 'sinc1'];
const _CLK_SEL_NAMES = ['r31[16]', 'own', 'shared', 'rsvd'];

function setPeripheralActive(cardId, active, muxName) {
  const card = document.getElementById(cardId);
  if (!card) return;
  card.dataset.active = String(active);
  const name = card.querySelector('.periph-mux-name');
  if (name) name.textContent = muxName;
}

const _MUX_NAMES = { gpio: 'GPIO', perif: 'Peripheral Interface', sd: 'SD (Sigma-Delta)' };

function updateSDPanel(io) {
  const sdSection = document.getElementById('sd-interface');
  if (!sdSection) return;

  // The R30/R31 grids stay in every mux mode; this card only shows its
  // controls when the GP mux selects SD, otherwise an "inactive" notice.
  const active = !!io && io.mode === 'sd';
  setPeripheralActive('periph-sd-card', active, _MUX_NAMES[io && io.mode] || 'GPIO');
  if (!active) {
    sdSection.style.display = 'none';
    return;
  }
  sdSection.style.display = '';

  const sd = io.sd;
  if (!sd) return;

  // Mode info
  const infoEl = document.getElementById('sd-mode-info');
  if (infoEl) infoEl.textContent = currentCore === 'pru0' ? 'PRU0 owns Ch 0–2' : 'RTU0 owns Ch 0–2';

  // R30 decode
  const r30El = document.getElementById('sd-r30-decode');
  if (r30El) {
    r30El.innerHTML = '<span style="color:var(--accent);">R30:</span> ' +
      `<span class="sd-r30-field">[29:26] ch_sel=<b>${sd.ch_sel}</b></span>` +
      `<span class="sd-r30-field">[25] sd_en=<b style="color:var(--green);">${sd.sd_en ? 1 : 0}</b></span>` +
      `<span class="sd-r30-field">[24] snoop=<b>${sd.snoop ? 1 : 0}</b></span>` +
      `<span class="sd-r30-field">[23] data_sel=<b>${sd.data_sel ? 1 : 0}</b></span>`;
  }

  // Channel cards
  const chContainer = document.getElementById('sd-channels');
  if (chContainer) {
    chContainer.innerHTML = '';
    (sd.channels || []).forEach(ch => {
      const card = document.createElement('div');
      card.className = 'sd-channel-card' + (ch.selected ? ' selected' : '');
      const cfg = ch.config || {};
      const accName = _ACC_SEL_NAMES[cfg.acc_sel || 0] || 'sinc3';
      const clkName = _CLK_SEL_NAMES[cfg.clk_sel || 0] || 'own';
      const titleColor = ch.selected ? 'var(--accent)' : 'var(--text-dim)';
      const dotColor = ch.valid ? 'var(--green)' : 'var(--gray)';
      card.innerHTML = `
        <div class="sd-channel-title" style="color:${titleColor};">
          CH ${ch.id} <span style="color:${dotColor};">●</span>${ch.selected ? ' <span style="font-size:9px;">★</span>' : ''}
        </div>
        <div class="sd-channel-config">${clkName} | OSR:${cfg.osr || ch.osr} | ${accName}</div>
        <div class="sd-acc-row">acc1: <span class="sd-acc-val">0x${(ch.acc1 || 0).toString(16).toUpperCase().padStart(4,'0')}</span></div>
        <div class="sd-acc-row">acc2: <span class="sd-acc-val">0x${(ch.acc2 || 0).toString(16).toUpperCase().padStart(4,'0')}</span></div>
        <div class="sd-acc-row">acc3: <span class="sd-acc-val">0x${(ch.acc3 || 0).toString(16).toUpperCase().padStart(6,'0')}</span></div>
        <div class="sd-status">
          <div style="color:${ch.valid ? 'var(--accent)' : 'var(--text-dim)'};">ovf=${ch.ovf ? 1 : 0} valid=<b style="color:${ch.valid ? 'var(--green)' : 'var(--gray)'};">${ch.valid ? 1 : 0}</b></div>
          <div style="color:var(--text);">data=0x${(ch.shadow_acc3 || 0).toString(16).toUpperCase().padStart(7,'0')}</div>
        </div>`;
      chContainer.appendChild(card);
    });
  }

  // Pattern generator
  const pgContainer = document.getElementById('sd-pattern-gen');
  // Skip rebuild only when the user is actively editing a number input inside the
  // card — not when a <select> has focus, because a signal-type change requires
  // restructuring the rows (dc shows dc_level, sine shows amplitude/period/phase).
  const _pgFocused = document.activeElement;
  const _pgSkip = pgContainer && pgContainer.contains(_pgFocused) && _pgFocused.tagName === 'INPUT';
  if (pgContainer && !_pgSkip) {
    pgContainer.innerHTML = '';
    (sd.modulators || []).forEach((mod, i) => {
      const card = document.createElement('div');
      card.className = 'sd-mod-card';
      let rows = `<div class="sd-mod-title">CH ${i} Modulator</div>`;
      rows += `<div class="sd-mod-row"><span class="sd-mod-label">Signal:</span>
        <span class="sd-mod-value"><select data-ch="${i}" data-param="signal">
          <option value="dc"${mod.signal === 'dc' ? ' selected' : ''}>DC</option>
          <option value="sine"${mod.signal === 'sine' ? ' selected' : ''}>Sine</option>
        </select></span></div>`;
      rows += `<div class="sd-mod-row"><span class="sd-mod-label">Clk MHz:</span>
        <span class="sd-mod-value"><input type="number" data-ch="${i}" data-param="sd_clock_mhz"
          value="${mod.sd_clock_mhz}" min="10" max="40" step="1"></span></div>`;
      if (mod.signal === 'dc') {
        rows += `<div class="sd-mod-row"><span class="sd-mod-label">DC Level:</span>
          <span class="sd-mod-value"><input type="number" data-ch="${i}" data-param="dc_level"
            value="${mod.dc_level}" min="-1" max="1" step="0.1"></span></div>`;
      } else {
        rows += `<div class="sd-mod-row"><span class="sd-mod-label">Amp:</span>
          <span class="sd-mod-value"><input type="number" data-ch="${i}" data-param="amplitude"
            value="${mod.amplitude}" min="0" max="1" step="0.1"></span></div>`;
        rows += `<div class="sd-mod-row"><span class="sd-mod-label">Period:</span>
          <span class="sd-mod-value"><input type="number" data-ch="${i}" data-param="period"
            value="${mod.period}" min="64" max="65536" step="64"></span></div>`;
        rows += `<div class="sd-mod-row"><span class="sd-mod-label">Phase°:</span>
          <span class="sd-mod-value"><input type="number" data-ch="${i}" data-param="phase_deg"
            value="${mod.phase_deg}" min="0" max="360" step="1"></span></div>`;
      }
      card.innerHTML = rows;
      pgContainer.appendChild(card);
    });

    // Event listeners for pattern gen controls
    pgContainer.querySelectorAll('select[data-param], input[data-param]').forEach(el => {
      const doSend = () => {
        const ch = parseInt(el.dataset.ch, 10);
        const param = el.dataset.param;
        const value = el.type === 'number' ? parseFloat(el.value) : el.value;
        if (el.type === 'number' && isNaN(value)) return;
        sendAction({ action: 'set_sd_modulator', core: currentCore, channel: ch, params: { [param]: value } });
      };
      el.addEventListener('change', doSend);
      // Also send on `input` so changes reach the server immediately on each
      // spinner click or keystroke — without waiting for blur/change on focus loss.
      if (el.type === 'number') el.addEventListener('input', doSend);
    });
  }

  // Config chips
  const chipsEl = document.getElementById('sd-config-chips');
  if (chipsEl && sd.channels) {
    chipsEl.innerHTML = '';
    sd.channels.forEach((ch, i) => {
      const cfg = ch.config || {};
      const accName = _ACC_SEL_NAMES[cfg.acc_sel || 0] || 'sinc3';
      const btn = document.createElement('button');
      btn.className = 'sd-config-chip';
      btn.textContent = `Ch${i}: OSR=${cfg.osr || ch.osr} ${accName}`;
      // Clicking opens a prompt to edit OSR
      btn.addEventListener('click', () => {
        const newOsr = parseInt(prompt(`Channel ${i} OSR (4-256):`, String(cfg.osr || ch.osr)), 10);
        if (newOsr && newOsr >= 4 && newOsr <= 256) {
          const sampleSize = newOsr - 1;
          const addr = 0x2604C + i * 8;
          sendAction({ action: 'write_sd_register', core: currentCore, addr, value: sampleSize });
        }
      });
      chipsEl.appendChild(btn);
    });
  }
}

// ---- Peripheral Interface (3-channel) panel --------------------------------

function _fifoHex(arr) {
  if (!arr || !arr.length) return '<span style="color:var(--text-dim);">empty</span>';
  return arr.map(b => '0x' + b.toString(16).toUpperCase().padStart(2, '0')).join(' ');
}

function updatePerifPanel(io) {
  const sec = document.getElementById('perif-interface');
  if (!sec) return;

  const active = !!io && io.mode === 'perif';
  setPeripheralActive('periph-pi-card', active, _MUX_NAMES[io && io.mode] || 'GPIO');
  if (!active) { sec.style.display = 'none'; return; }
  sec.style.display = '';

  const p = io.perif;
  if (!p) return;

  const info = document.getElementById('perif-mode-info');
  if (info) {
    info.textContent = (currentCore === 'pru0' ? 'PRU0' : 'PRU1') +
      ' · 3 channels · ch_sel=' + p.ch_sel;
  }

  // Shared clock / decode row
  const dec = document.getElementById('perif-r30-decode');
  if (dec) {
    const sh = p.shared || {};
    dec.innerHTML = '<span style="color:var(--accent);">shared:</span> ' +
      `<span class="perif-r30-field">tx_clk_sel=<b>${sh.tx_clk_sel ?? 0}</b></span>` +
      `<span class="perif-r30-field">tx_div=<b>${sh.tx_div_factor ?? 0}</b></span>` +
      `<span class="perif-r30-field">rx_clk_sel=<b>${sh.rx_clk_sel ?? 0}</b></span>` +
      `<span class="perif-r30-field">rx_div=<b>${sh.rx_div_factor ?? 0}</b></span>` +
      `<span class="perif-r30-field">rx_ss=<b>${sh.rx_sample_size ?? 0}</b></span>` +
      `<span class="perif-r30-field">sb_pol=<b>${sh.rx_sb_pol ?? 1}</b></span>`;
  }

  // CFG register editor (skip rebuild while the user edits an input)
  const cfgRegs = document.getElementById('perif-cfg-regs');
  if (cfgRegs) {
    const sh = p.shared || {};
    const cfgFocus = document.activeElement;
    const cfgEditing = cfgRegs.contains(cfgFocus) && cfgFocus.tagName === 'INPUT';
    if (sh.base_addr != null && !cfgEditing) {
      const hex8 = v => '0x' + (v >>> 0).toString(16).toUpperCase().padStart(8, '0');
      cfgRegs.innerHTML = '';
      [['RXCFG', 0x0, sh.rxcfg], ['TXCFG', 0x4, sh.txcfg]].forEach(([name, off, val]) => {
        const addr = sh.base_addr + off;
        const row = document.createElement('div');
        row.className = 'perif-cfgreg-row';
        row.innerHTML = `
          <span class="perif-cfgreg-name">${name}</span>
          <span class="perif-cfgreg-addr">@0x${addr.toString(16).toUpperCase()}</span>
          <input type="text" spellcheck="false" value="${hex8(val ?? 0)}">
          <button class="perif-cfgreg-btn" data-addr="${addr}">Apply</button>
          <span class="perif-cfgreg-err"></span>`;
        cfgRegs.appendChild(row);
      });
      cfgRegs.querySelectorAll('.perif-cfgreg-btn').forEach(btn => {
        btn.addEventListener('click', () => {
          const row = btn.closest('.perif-cfgreg-row');
          const err = row.querySelector('.perif-cfgreg-err');
          const v = parseHexOrDec(row.querySelector('input').value.trim());
          if (isNaN(v) || v < 0 || v > 0xFFFFFFFF) {
            err.textContent = 'invalid value';
            return;
          }
          err.textContent = '';
          sendAction({ action: 'write_perif_register', core: currentCore,
                       addr: parseInt(btn.dataset.addr, 10), value: v });
        });
      });
    }
  }

  // Channel cards
  const cont = document.getElementById('perif-channels');
  if (cont) {
    cont.innerHTML = '';
    (p.channels || []).forEach(ch => {
      const cfg = ch.config || {};
      const card = document.createElement('div');
      card.className = 'perif-channel-card' + (ch.busy ? ' busy' : '');
      const flag = (name, on, warn) =>
        `<span class="${on ? (warn ? 'warn' : 'on') : ''}">${name}=${on ? 1 : 0}</span>`;
      card.innerHTML = `
        <div class="perif-channel-title">CH ${ch.id} · ${ch.fsm}${ch.busy ? ' ●' : ''}</div>
        <div class="perif-fifo">TX FIFO: <b>${_fifoHex(ch.tx_fifo)}</b></div>
        <div class="perif-fifo">RX FIFO: <b>${_fifoHex(ch.rx_fifo)}</b></div>
        <div class="perif-flags">
          ${flag('busy', ch.busy)} ${flag('ovr', ch.tx_overrun, true)}
          ${flag('unr', ch.tx_underrun, true)} ${flag('rx_en', ch.rx_en)}
          ${flag('val', ch.rx_valid)} ${flag('ovf', ch.rx_ovf, true)}
          ${flag('eof', ch.rx_eof)}
        </div>
        <div class="perif-cfg">
          txframe=${cfg.tx_frame_size ?? 0}b · rxframe=${cfg.rx_frame_size ?? 0}B ·
          wire=${cfg.tx_wire_delay ?? 0} · tst=${cfg.tst_delay ?? 0} ·
          clkmode=${ch.clk_mode} · swap=${cfg.tx_swap_data_en ?? 0}
        </div>`;
      cont.appendChild(card);
    });
  }

  // Loopback control (skip rebuild while the user edits an input)
  const lb = document.getElementById('perif-loopback');
  const focused = document.activeElement;
  const skip = lb && lb.contains(focused) && (focused.tagName === 'INPUT' || focused.tagName === 'SELECT');
  const lbState = io.loopback;
  if (lb && lbState && !skip) {
    lb.innerHTML = '';
    (lbState.channels || []).forEach(c => {
      const row = document.createElement('div');
      row.className = 'perif-lb-row';
      row.innerHTML = `
        <label><input type="checkbox" data-ch="${c.channel}" data-f="enabled" ${c.enabled ? 'checked' : ''}> ch${c.channel}</label>
        <label>lat ns <input type="number" data-ch="${c.channel}" data-f="latency_ns" value="${c.latency_ns}" step="0.5"></label>
        <label>jit ns <input type="number" data-ch="${c.channel}" data-f="jitter_ns" value="${c.jitter_ns}" step="0.5" min="0"></label>
        <label>drift ppm <input type="number" data-ch="${c.channel}" data-f="drift_ppm" value="${c.drift_ppm}" step="1" min="-100" max="100"></label>
        <button class="perif-lb-btn" data-ch="${c.channel}">Apply</button>`;
      lb.appendChild(row);
    });
    lb.querySelectorAll('.perif-lb-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const ch = parseInt(btn.dataset.ch, 10);
        const row = btn.closest('.perif-lb-row');
        const get = (f) => row.querySelector(`[data-f="${f}"]`);
        sendAction({
          action: 'perif_loopback',
          core: currentCore,
          channel: ch,
          enabled: get('enabled').checked,
          latency_ns: parseFloat(get('latency_ns').value) || 0,
          jitter_ns: parseFloat(get('jitter_ns').value) || 0,
          drift_ppm: parseFloat(get('drift_ppm').value) || 0,
        });
      });
    });
  }
}

// ---- TCA9538 I2C IO expander ------------------------------------------------

const _hex2 = v => `0x${v.toString(16).toUpperCase().padStart(2, '0')}`;

// Parse "0x23" / "35" into a 7-bit I2C address, or null when it is not one.
function parseI2CAddress(text) {
  const match = /^(?:0[xX]([0-9a-fA-F]{1,2})|([0-9]{1,3}))$/.exec(String(text).trim());
  if (!match) return null;
  const value = match[1] !== undefined ? parseInt(match[1], 16) : parseInt(match[2], 10);
  return value <= 0x7F ? value : null;
}

// Eight pin boxes, P0 first, each showing its level as a digit (not colour only).
function renderI2CLeds(container, levels) {
  container.replaceChildren();
  levels.forEach((level, i) => {
    const led = document.createElement('div');
    led.className = 'i2c-led' + (level ? ' on' : '');
    led.setAttribute('role', 'img');
    led.setAttribute('aria-label', `P${i} ${level ? 'high' : 'low or not driven'}`);
    led.title = `P${i}`;
    led.textContent = level ? '1' : '0';
    container.appendChild(led);
  });
}

function i2cTransactionText(t) {
  const regStr = t.reg === null || t.reg === undefined ? '--' : _hex2(t.reg);
  const dataStr = t.data === null || t.data === undefined ? '--' : _hex2(t.data);
  return `addr=0x${t.address.toString(16).toUpperCase()} reg=${regStr} data=${dataStr} ${t.ack ? 'ACK' : 'NACK'}`;
}

// Legacy attach (i2c_attach / pru_i2c_attach, deprecated): state.io.i2c.
function updateI2CPanel(io) {
  const section = document.getElementById('i2c-interface');
  if (!section) return;

  const i2c = io && io.i2c;
  if (!i2c || !i2c.saw_start) {
    section.style.display = 'none';
    return;
  }
  section.style.display = '';

  const infoEl = document.getElementById('i2c-mode-info');
  if (infoEl) {
    infoEl.textContent = `addr=0x${i2c.address.toString(16).toUpperCase()} ` +
      `CONFIG=${_hex2(i2c.config_reg)}`;
  }

  const ledContainer = document.getElementById('i2c-leds');
  if (ledContainer) {
    const driven = i2c.output_reg & (~i2c.config_reg & 0xFF);
    renderI2CLeds(ledContainer, Array.from({ length: 8 }, (_, i) => (driven >> i) & 1));
  }

  const logEl = document.getElementById('i2c-log');
  if (logEl && i2c.last_transaction) logEl.textContent = i2cTransactionText(i2c.last_transaction);
}

// TCA9538 card in Devices: the first expander attached to the selected core.
function updateTcaCard(tcaDevices, core) {
  const empty = document.getElementById('tca-empty-state');
  const state = document.getElementById('tca-state');
  const detachButton = document.getElementById('tca-detach-button');
  if (!empty || !state) return;
  const device = tcaDevices[0];
  empty.textContent = device
    ? `${device.name} attached to ${core} at 0x${device.address.toString(16).toUpperCase()} ` +
      `(SCL pin ${device.scl_pin}, SDA pin ${device.sda_pin}).`
    : `No TCA9538 attached to ${core}.`;
  if (detachButton) {
    detachButton.hidden = !device;
    detachButton.dataset.name = device ? device.name : '';
  }
  state.hidden = !device;
  if (!device) return;
  renderI2CLeds(document.getElementById('tca-leds'), device.levels || []);
  const driven = (device.driven_mask || 0) === 0
    ? 'all pins are inputs (CONFIG 0xFF), none driven' : `driven pins mask ${_hex2(device.driven_mask)}`;
  document.getElementById('tca-registers').textContent =
    `OUTPUT=${_hex2(device.output_reg)}  POLARITY=${_hex2(device.polarity_reg)}  ` +
    `CONFIG=${_hex2(device.config_reg)}  \u00b7 ${driven}\n` +
    `${device.events || 0} bus event${device.events === 1 ? '' : 's'} \u00b7 ` +
    `${device.faults || 0} fault${device.faults === 1 ? '' : 's'} \u00b7 state ${device.protocol_state}`;
  document.getElementById('tca-log').textContent = device.last_transaction
    ? i2cTransactionText(device.last_transaction) : 'No transaction yet.';
}

function showDeviceError(errors) {
  const errorEl = document.getElementById('device-error');
  if (!errorEl) {
    showErrors(errors);
    return;
  }
  errorEl.textContent = Array.isArray(errors) ? errors.join('\n') : String(errors || 'Device action failed');
  errorEl.hidden = false;
}

function clearDeviceError() {
  const errorEl = document.getElementById('device-error');
  if (!errorEl) return;
  errorEl.textContent = '';
  errorEl.hidden = true;
}

function updateDevicePanel(io, core) {
  const panel = document.getElementById('device-runtime-panel');
  if (!panel || !io) return;

  const incomingCore = core || currentCore;
  if (incomingCore !== devicePanelCore) return;
  devicePanelCore = incomingCore;
  const bus = io && io.device_bus ? io.device_bus : {};
  const devices = Array.isArray(bus.devices) ? bus.devices : [];
  const events = Array.isArray(bus.events) ? bus.events : [];
  const faults = Array.isArray(bus.faults) ? bus.faults : [];
  const list = document.getElementById('ssi-device-list');

  const coreDevices = devices.filter(device => device.core === devicePanelCore);
  const isSsiDevice = device => Number.isInteger(device.clock_pin) && Number.isInteger(device.data_pin);
  const ssiDevices = coreDevices.filter(isSsiDevice);
  updateTcaCard(coreDevices.filter(device => device.model === 'tca9538'), devicePanelCore);
  const empty = document.getElementById('ssi-empty-state');
  if (empty) {
    empty.textContent = ssiDevices.length
      ? `${ssiDevices.length} SSI encoder${ssiDevices.length === 1 ? '' : 's'} attached to ${devicePanelCore}.`
      : `No SSI encoder attached to ${devicePanelCore}.`;
  }
  if (list) {
    const existingRows = new Map(
      Array.from(list.children, row => [row.dataset.deviceName, row])
    );
    const nextRows = [];
    for (const device of coreDevices) {
      let row = existingRows.get(device.name);
      if (row && row.dataset.kind !== (isSsiDevice(device) ? 'ssi' : 'generic')) {
        row.remove();
        row = undefined;
        existingRows.delete(device.name);
      }
      if (!isSsiDevice(device)) {
        if (row) existingRows.delete(device.name);
        nextRows.push(updateGenericDeviceRow(row, device, faults));
        continue;
      }
      if (row) {
        existingRows.delete(device.name);
      } else {
        row = document.createElement('div');
        row.className = 'runtime-device-row';
        row.dataset.deviceName = device.name;
        row.dataset.kind = 'ssi';

        const title = document.createElement('div');
        title.className = 'runtime-device-row-title';
        row.appendChild(title);

        const detail = document.createElement('div');
        detail.className = 'runtime-device-row-detail';
        detail.dataset.role = 'detail';
        row.appendChild(detail);

        for (const [key, text] of [['position', 'Set next position'], ['error', 'Set next error']]) {
          const label = document.createElement('label');
          label.className = `runtime-device-field runtime-device-${key}-field`;
          label.dataset.role = `${key}-field`;
          label.textContent = text;
          const input = document.createElement('input');
          input.type = 'number';
          input.min = '0';
          input.step = '1';
          input.required = true;
          input.dataset[key] = 'true';
          input.addEventListener('input', () => {
            input.dataset.dirty = 'true';
            delete input.dataset.pending;
          });
          label.appendChild(input);
          row.appendChild(label);
        }

        const actions = document.createElement('div');
        actions.className = 'runtime-device-actions';
        for (const [action, label] of [['set-position', 'Set position'], ['set-error', 'Set error'], ['detach', 'Detach']]) {
          const button = document.createElement('button');
          button.className = 'runtime-device-button btn-17';
          button.type = 'button';
          setButtonLabel(button, label);
          button.dataset.deviceAction = action;
          actions.appendChild(button);
        }
        row.appendChild(actions);
      }

      row.querySelector('.runtime-device-row-title').textContent = device.name;
      const detail = row.querySelector('[data-role="detail"]');
      detail.textContent = `CLK GPO ${device.clock_pin} · DATA GPI ${device.data_pin} · ` +
        `${device.preset ? `${device.preset} · ` : ''}` +
        `${device.resolution}-bit ${device.encoding} · position ${device.position} · ` +
        `${device.error_bits ? `error ${device.error} · ` : ''}` +
        `${device.frames_captured || 0} frame${device.frames_captured === 1 ? '' : 's'} · ` +
        `${device.bits_clocked || 0}/${device.resolution} bits (${device.state || 'idle'})`;

      const deviceEvents = events.filter(event => event.device === device.name);
      const lastFrame = deviceEvents.slice().reverse().find(event => event.kind === 'frame');
      let frame = row.querySelector('[data-role="frame"]');
      if (!frame) {
        frame = document.createElement('div');
        frame.className = 'runtime-device-row-detail';
        frame.dataset.role = 'frame';
        row.insertBefore(frame, row.querySelector('.runtime-device-field'));
      }
      frame.hidden = !lastFrame;
      if (lastFrame) {
        const frameError = lastFrame.error === undefined ? '' : ` (error ${lastFrame.error})`;
        frame.textContent = `Latest frame: ${lastFrame.position}${frameError} at cycle ${lastFrame.cycle}`;
      }
      const lastFaultEvent = deviceEvents.slice().reverse().find(event => event.kind === 'fault');
      const lastFault = faults.slice().reverse().find(message => message.startsWith(`${device.name}:`));
      let fault = row.querySelector('[data-role="fault"]');
      if (!fault) {
        fault = document.createElement('div');
        fault.className = 'runtime-device-error';
        fault.dataset.role = 'fault';
        row.insertBefore(fault, row.querySelector('.runtime-device-field'));
      }
      fault.hidden = !lastFaultEvent && !lastFault;
      if (lastFaultEvent || lastFault) {
        fault.textContent = `Latest fault: ${lastFaultEvent ? lastFaultEvent.message : lastFault.slice(device.name.length + 1).trim()}`;
      }

      syncSsiSetter(row.querySelector('input[data-position]'), device.position,
        ssiFieldMax(device.position_bits || device.resolution));
      const hasError = device.error_bits > 0;
      row.querySelector('[data-role="error-field"]').hidden = !hasError;
      row.querySelector('button[data-device-action="set-error"]').hidden = !hasError;
      if (hasError) {
        syncSsiSetter(row.querySelector('input[data-error]'), device.error,
          ssiFieldMax(device.error_bits));
      }
      for (const button of row.querySelectorAll('button[data-device-action]')) {
        button.dataset.name = device.name;
      }
      nextRows.push(row);
    }
    existingRows.forEach(row => row.remove());
    nextRows.forEach((row, index) => {
      const current = list.children[index];
      if (current !== row) list.insertBefore(row, current || null);
    });
  }
}

// One row for any attached device that is not an SSI encoder (TCA9538, ...).
function updateGenericDeviceRow(row, device, faults) {
  if (!row) {
    row = document.createElement('div');
    row.className = 'runtime-device-row';
    row.dataset.deviceName = device.name;
    row.dataset.kind = 'generic';
    const title = document.createElement('div');
    title.className = 'runtime-device-row-title';
    row.appendChild(title);
    const detail = document.createElement('div');
    detail.className = 'runtime-device-row-detail';
    detail.dataset.role = 'detail';
    row.appendChild(detail);
    const fault = document.createElement('div');
    fault.className = 'runtime-device-error';
    fault.dataset.role = 'fault';
    row.appendChild(fault);
    const actions = document.createElement('div');
    actions.className = 'runtime-device-actions';
    row.appendChild(actions);
  }
  const isTca = device.model === 'tca9538';
  row.querySelector('.runtime-device-row-title').textContent = device.name;
  row.querySelector('[data-role="detail"]').textContent = isTca
    ? `I2C expander (tca9538) \u00b7 ${device.core} \u00b7 address 0x${device.address.toString(16).toUpperCase()} \u00b7 ` +
      `SCL pin ${device.scl_pin} \u00b7 SDA pin ${device.sda_pin} \u00b7 OUTPUT=${_hex2(device.output_reg)} ` +
      `CONFIG=${_hex2(device.config_reg)}`
    : `${device.model || 'device'} \u00b7 ${device.core}`;
  const lastFault = faults.slice().reverse().find(message => message.startsWith(`${device.name}:`));
  const fault = row.querySelector('[data-role="fault"]');
  fault.hidden = !lastFault;
  fault.textContent = lastFault ? `Latest fault (${device.faults} total): ${lastFault.slice(device.name.length + 1).trim()}` : '';
  const actions = row.querySelector('.runtime-device-actions');
  const wanted = ['detach'];
  if (actions.children.length !== wanted.length) {
    actions.replaceChildren();
    for (const action of wanted) {
      const button = document.createElement('button');
      button.className = 'runtime-device-button btn-17';
      button.type = 'button';
      setButtonLabel(button, 'Detach');
      button.dataset.deviceAction = action;
      actions.appendChild(button);
    }
  }
  for (const button of actions.children) button.dataset.name = device.name;
  return row;
}

// The UI sends numbers, so wide fields are limited to 2^53 - 1.
function ssiFieldMax(bits) {
  return Math.min(2 ** bits - 1, Number.MAX_SAFE_INTEGER);
}

function syncSsiSetter(input, value, max) {
  input.min = '0';
  input.max = String(max);
  input.step = '1';
  input.required = true;
  if (input.dataset.pending === String(value)) {
    delete input.dataset.pending;
    delete input.dataset.dirty;
  }
  if (input.dataset.dirty !== 'true') input.value = String(value);
}

// ---- Signal graph — buffer -------------------------------------------------

/**
 * Push one sample into the circular buffer.
 * sample = { step, mode, gpo: [20], gpi: [20], perif: [3], perifOe: [3],
 *            perifClk: [3], mem: [number|null, ...] }
 */
function graphPushSample(sample) {
  signalGraph.buf[signalGraph.head] = sample;
  signalGraph.head = (signalGraph.head + 1) % signalGraph.windowSize;
  if (signalGraph.fill < signalGraph.windowSize) signalGraph.fill++;
  // Show Export CSV once we have data
  const exportRow = document.getElementById("graph-export-row");
  const countEl   = document.getElementById("graph-sample-count");
  if (exportRow && signalGraph.fill > 0) {
    exportRow.style.display = "";
    if (countEl) countEl.textContent = `${signalGraph.fill} samples recorded`;
  }
}

/**
 * Return samples in chronological order (oldest first).
 */
function graphGetSamples() {
  const { buf, head, fill, windowSize } = signalGraph;
  if (fill === 0) return [];
  const start = fill < windowSize ? 0 : head;
  const out = [];
  for (let i = 0; i < fill; i++) {
    out.push(buf[(start + i) % windowSize]);
  }
  return out;
}

// ---- UART decoder ----------------------------------------------------------

/**
 * Decode a UART 8N1 bit stream from a flat array of 0/1 values.
 * Each element is one simulator step sample of GPO0.
 * Returns { bytes: number[], tBit: number, error: string|null }
 *   error: 'empty' | 'noisy' | 'idle' | null
 */
function decodeUARTBits(bits) {
  if (!bits || bits.length === 0) return { bytes: [], tBit: 0, error: 'empty' };

  // Run-length encode
  const runs = [];
  let i = 0;
  while (i < bits.length) {
    const bit = bits[i];
    let len = 0;
    while (i < bits.length && bits[i] === bit) { i++; len++; }
    runs.push({ bit, len });
  }

  // Auto-detect bit period = minimum run length
  const tBit = Math.min(...runs.map(r => r.len));
  if (tBit < 2) return { bytes: [], tBit: 0, error: 'noisy' };
  if (runs.every(r => r.bit === 1)) return { bytes: [], tBit: 0, error: 'idle' };

  // Decode UART frames (8N1: 1 start LOW, 8 data LSB-first, 1 stop HIGH)
  const bytes = [];
  let pos = 0;
  while (pos < bits.length) {
    if (bits[pos] === 1) { pos++; continue; }        // idle/stop, skip
    const start = pos;

    // Guard: start-bit run must be >= T/2 to reject glitches
    let startLen = 0;
    let p = pos;
    while (p < bits.length && bits[p] === 0) { p++; startLen++; }
    if (startLen < tBit * 0.5) { pos++; continue; }

    // Sample 8 data bits at midpoints: T*(n+1.5) from start of START bit
    let byteVal = 0;
    let valid = true;
    for (let n = 0; n < 8; n++) {
      const samplePos = start + Math.floor(tBit * (n + 1.5));
      if (samplePos >= bits.length) { valid = false; break; }
      byteVal |= bits[samplePos] << n;
    }
    if (!valid) break;                               // partial frame, stop

    // Framing check: stop bit must be HIGH
    const stopPos = start + Math.floor(tBit * 9.5);
    if (stopPos < bits.length && bits[stopPos] === 0) {
      pos = start + tBit;                            // framing error — skip one T, retry
      continue;
    }

    bytes.push(byteVal);
    pos = start + Math.floor(tBit * 10);             // advance past complete frame
  }

  return { bytes, tBit, error: null };
}

/**
 * Extract GPO0 from signal graph samples and call decodeUARTBits.
 * samples: return value of graphGetSamples().
 * Each sample is expanded by its step-count delta so that Run-mode
 * batching (1000 steps/message) produces the correct bit widths.
 */
function decodeUART(samples) {
  const bits = [];
  for (let i = 0; i < samples.length; i++) {
    const val = (samples[i].gpo && samples[i].gpo[0] !== undefined) ? (samples[i].gpo[0] ? 1 : 0) : 1;
    const nextStep = i + 1 < samples.length ? samples[i + 1].step : samples[i].step + 1;
    const weight = Math.max(1, nextStep - samples[i].step);
    for (let j = 0; j < weight; j++) bits.push(val);
  }
  return decodeUARTBits(bits);
}

/**
 * Render decoded bytes as an HTML string.
 * CR → \r, LF → \n in accent colour; non-printable → \xNN dim; else literal.
 */
function renderUARTBytes(bytes) {
  return bytes.map(b => {
    if (b === 0x0D) return '<span class="uart-esc">\\r</span>';
    if (b === 0x0A) return '<span class="uart-esc">\\n</span>';
    if (b >= 0x20 && b <= 0x7E) return String.fromCharCode(b).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return `<span class="uart-esc">\\x${b.toString(16).padStart(2, '0').toUpperCase()}</span>`;
  }).join('');
}

/**
 * Resize the circular buffer to newSize, keeping the most recent samples.
 */
function graphResizeWindow(newSize) {
  const samples = graphGetSamples(); // oldest → newest
  signalGraph.windowSize = newSize;
  signalGraph.buf = new Array(newSize);
  signalGraph.head = 0;
  signalGraph.fill = 0;
  // Re-insert keeping at most the last newSize samples
  const keep = samples.slice(-newSize);
  keep.forEach(s => graphPushSample(s));
}

// ---- Signal graph — sampling -----------------------------------------------

/**
 * Called on every state message while recording === true.
 * Pushes a new sample and fires read_memory for each memory channel.
 */
const GRAPH_MEM_BPS = { uint8: 1, uint16: 2, uint32: 4, int32: 4 };

function graphSample(state) {
  // Always refresh memory snapshots if channels are configured
  signalGraph.memChannels.forEach((ch, i) => {
    sendAction({
      action: "read_memory",
      addr: ch.addr,
      length: ch.count * (GRAPH_MEM_BPS[ch.format] || 4),
      tag: `graph-M${i}`,
    });
  });

  // A run loop's samples already arrived in a "capture" message; sampling this
  // closing state push too would append a duplicate of its last sample.
  if (!signalGraph.recording || state.captured) return;
  const perifChannels = (state.io.perif && state.io.perif.channels) || [];
  const sample = {
    step: state.instruction_count,
    core: state.core || currentCore,
    // IO mux mode at capture time: in perif mode the GPO/GPI pins are owned by
    // the Peripheral Interface, so R30/R31 must not be plotted as pin state.
    mode: state.io.mode || "gpio",
    gpo: (state.io.gpo_pins || []).slice(0, 20),
    gpi: (state.io.gpi_pins || []).slice(0, 20),
    perif: perifChannels.map(ch => ch.tx_line ? 1 : 0),
    // Bit clock alongside the data line: the perif serializer has no framing
    // of its own, so the clock is the only reference for where bits start.
    perifClk: perifChannels.map(ch => ch.tx_clk_pin ? 1 : 0),
    // Output enable: shows when the channel actually drives the pad.
    perifOe: perifChannels.map(ch => ch.tx_out_en ? 1 : 0),
  };
  graphPushSample(sample);
}

/**
 * Called when a "capture" message arrives — the per-instruction samples the
 * server took inside a run loop. Run executes up to `max_steps` instructions
 * per round-trip, so sampling only its closing state push gives one sample per
 * 100+ instructions: far too coarse for a perif bit (2 core cycles at the
 * channel-0 N=2 divider), which is why a Run-mode capture looked empty while
 * the same firmware traced fine under SIM (one instruction per push).
 *
 * Wire format is packed ints, see _capture_sample() in ui/server.py:
 *   [step, r30(20 bits), gpi bits, perif out bits, out_en bits, clk bits]
 * A multi-core run appends [r30, gpi bits] per name in msg.partners.
 */
function graphHandleCapture(msg) {
  if (!signalGraph.recording) return;
  const mode = msg.mode || "gpio";
  // Single-shot, perif captures only: those sample every instruction, so a run
  // fills the whole window within a few ms of wall clock and a rolling buffer
  // would just blur — evicting the transmission before anyone could look at it.
  // Fill once, then stop recording, the way a logic analyzer does. GP-mode
  // captures are decimated 100:1 and keep rolling as before.
  const singleShot = mode === "perif";
  for (const s of (msg.samples || [])) {
    if (singleShot && signalGraph.fill >= signalGraph.windowSize) {
      graphSetRecording(false);
      break;
    }
    const [step, r30, gpiBits, outBits, oeBits, clkBits] = s;
    const pins = bits => Array.from({ length: 20 }, (_, i) => (bits >> i) & 1);
    graphPushSample({
      step,
      mode,
      core: msg.core,
      peers: (msg.partners || []).map((name, k) => (
        { name, gpo: pins(s[6 + 2 * k]), gpi: pins(s[7 + 2 * k]) })),
      gpo: Array.from({ length: 20 }, (_, i) => (r30 >> i) & 1),
      gpi: Array.from({ length: 20 }, (_, i) => (gpiBits >> i) & 1),
      perif: [0, 1, 2].map(i => (outBits >> i) & 1),
      perifOe: [0, 1, 2].map(i => (oeBits >> i) & 1),
      perifClk: [0, 1, 2].map(i => (clkBits >> i) & 1),
    });
  }
}

/**
 * Called when a read_memory response with tag "graph-M*" arrives.
 * Back-fills the value into the most recently pushed sample.
 */
function _graphChannelIdxFromTag(tag) {
  return parseInt(tag.slice(7), 10); // skip "graph-M"
}

function graphMarkChannelError(tag) {
  const idx = _graphChannelIdxFromTag(tag);
  if (isNaN(idx)) return;
  const row = document.querySelector(`.graph-mem-row[data-index="${idx}"]`);
  if (row) row.querySelector(".graph-ch-addr")?.classList.add("addr-error");
}

function graphHandleMemory(msg) {
  // tag format: "graph-M{channelIdx}"
  const idx = _graphChannelIdxFromTag(msg.tag);
  if (isNaN(idx) || idx >= signalGraph.memChannels.length) return;
  const ch = signalGraph.memChannels[idx];
  const raw = msg.data || msg.bytes || msg.values;
  if (!Array.isArray(raw) || raw.length === 0) return;

  // Decode bytes into array of samples (little-endian)
  const bps = GRAPH_MEM_BPS[ch.format] || 4;
  const count = Math.floor(raw.length / bps);
  const snapshot = new Array(count);
  for (let i = 0; i < count; i++) {
    const off = i * bps;
    let val = 0;
    for (let b = 0; b < bps; b++) val |= (raw[off + b] & 0xff) << (b * 8);
    snapshot[i] = (ch.format === 'int32') ? (val | 0) : (val >>> 0);
  }
  ch.snapshot = snapshot;

  const row = document.querySelector(`.graph-mem-row[data-index="${idx}"]`);
  if (row) row.querySelector(".graph-ch-addr")?.classList.remove("addr-error");
}

// ---- Signal graph — rendering ----------------------------------------------

function drawGraph() {
  drawDigitalGraph();
  drawMemGraph();
}

// Canvas colours come from the theme tokens in index.html (read at draw time).
function graphThemeColor(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

// Both themes change the tokens, so every themed canvas is redrawn.
document.addEventListener("pru-theme-changed", () => {
  drawGraph();
  if (typeof fillWaveCanvas !== "undefined" && fillWaveCanvas) drawWavePreview();
});

function graphCoreNames(samples) {
  const names = new Set();
  for (const sample of samples) {
    names.add(sample.core || "");
    for (const peer of sample.peers || []) names.add(peer.name);
  }
  return [...names];
}

function graphCoreSample(sample, name) {
  return (sample.core || "") === name ? sample
    : (sample.peers || []).find(peer => peer.name === name);
}

function drawDigitalGraph() {
  const canvas = document.getElementById("signal-graph-canvas");
  if (!canvas) return;
  const W = canvas.offsetWidth;
  const H = canvas.offsetHeight;
  if (W === 0 || H === 0) return;
  canvas.width  = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");

  // Background
  ctx.fillStyle = graphThemeColor("--graph-bg", "#1b2127");
  ctx.fillRect(0, 0, W, H);

  const samples = graphGetSamples();

  // Faint vertical grid lines (8 divisions)
  ctx.strokeStyle = graphThemeColor("--graph-grid", "#35414b");
  ctx.lineWidth = 1;
  for (let gx = 1; gx < 8; gx++) {
    const x = (gx / 8) * W;
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke();
  }

  // ---- Determine active digital channels (pin transitioned at least once) ----
  // In Peripheral mode the GPO/GPI pads belong to the Peripheral Interface, so
  // plotting R30/R31 bits there would show pins that do not exist on the wire.
  // Only the perif lanes (out / out_en / tx_clk) are drawn in that mode.
  const perifMode = samples.length > 0 &&
                    samples[samples.length - 1].mode === "perif";
  const activeDig = [];
  if (samples.length >= 2) {
    const names = graphCoreNames(samples);
    if (!perifMode) {
      // A multi-core capture plots every core's pins, prefixed by core name so
      // PRU0 GPI 16 and PRU1 GPO 16 (two ends of one wire) read apart.
      const cores = names.map(name => ({
        tag: names.length > 1 ? `${name.toUpperCase()} ` : "",
        samples: samples.map(s => graphCoreSample(s, name)),
      }));
      for (const kind of ["gpo", "gpi"]) {
        for (const c of cores) {
          for (let i = 0; i < 20; i++) {
            const data = c.samples.map(s => s ? (s[kind] || [])[i] || 0 : null);
            // Multi-core: a GPI that is sample-for-sample its own core's GPO
            // is just the readback of a pin it drives; the GPO lane shows it.
            // Any disagreement (contention, outside driver) keeps the lane.
            const own = cores.length > 1 && kind === "gpi" &&
              c.samples.every((s, j) => !s || data[j] === ((s.gpo || [])[i] || 0));
            const observed = data.filter(v => v !== null);
            if (!own && observed.some(v => v !== observed[0])) {
              activeDig.push({ label: `${c.tag}${kind.toUpperCase()} ${i}`,
                color: (kind === "gpo" ? GRAPH_GPO_COLORS : GRAPH_GPI_COLORS)[i], data });
            }
          }
        }
      }
    }
    const leads = names.filter(name => samples.some(s => (s.core || "") === name));
    for (const name of leads) {
      const tag = leads.length > 1 ? `${name.toUpperCase()} ` : "";
      const leadSamples = samples.map(s => (s.core || "") === name ? s : null);
      for (let i = 0; i < 3; i++) {
        // Data lane first, then out_en and the bit clock, so the group reads
        // together: out_en says when the pad is driven, the clock says where the
        // bits start (the perif serializer has no framing of its own).
        const out = leadSamples.map(s => s ? (s.perif?.[i] || 0) : null);
        const oe  = leadSamples.map(s => s ? (s.perifOe?.[i] || 0) : null);
        const clk = leadSamples.map(s => s ? (s.perifClk?.[i] || 0) : null);
        const moved = a => {
          const observed = a.filter(v => v !== null);
          return observed.some(v => v !== observed[0]);
        };
        // A channel that moved at all shows its full group, so a steady out_en
        // stays visible next to the data it qualifies.
        const chActive = moved(out) || moved(oe) || moved(clk);
        if (!chActive) continue;
        activeDig.push({ label: `${tag}perif${i}_out`,    color: GRAPH_PERIF_COLORS[i],     data: out });
        activeDig.push({ label: `${tag}perif${i}_out_en`, color: GRAPH_PERIF_OE_COLORS[i],  data: oe  });
        activeDig.push({ label: `${tag}perif${i}_clk`,    color: GRAPH_PERIF_CLK_COLORS[i], data: clk });
      }
    }
  }

  if (samples.length < 2) {
    _graphUpdateStepLabel(samples);
    _graphUpdateLegend([], "graph-legend");
    return;
  }

  const N = samples.length;

  // ---- Draw digital lanes --------------------------------------------------
  if (activeDig.length > 0) {
    const rowH = H / activeDig.length;
    activeDig.forEach((ch, ri) => {
      const yBase = ri * rowH;
      const yHigh = yBase + rowH * 0.12;
      const yLow  = yBase + rowH * 0.84;
      ctx.strokeStyle = ch.color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ch.data.forEach((v, i) => {
        if (v === null) return;
        const x = (i / (N - 1)) * W;
        const y = v ? yHigh : yLow;
        if (i === 0 || ch.data[i - 1] === null) { ctx.moveTo(x, y); return; }
        if (v !== ch.data[i - 1]) {
          const xm = ((i - 0.5) / (N - 1)) * W;
          ctx.lineTo(xm, ch.data[i - 1] ? yHigh : yLow);
          ctx.lineTo(xm, y);
        }
        if (v !== ch.data[i - 1] || i === N - 1 || ch.data[i + 1] === null) ctx.lineTo(x, y);   // flat runs add no vertex
      });
      ctx.stroke();
      ctx.fillStyle = ch.color;
      ctx.font = "8px Consolas, monospace";
      ctx.fillText(ch.label, 3, yBase + 9);
    });
  }

  _graphUpdateStepLabel(samples);
  _graphUpdateLegend(activeDig, "graph-legend");
}

function drawMemGraph() {
  const canvas = document.getElementById("mem-graph-canvas");
  if (!canvas) return;
  const W = canvas.offsetWidth;
  const H = canvas.offsetHeight;
  if (W === 0 || H === 0) return;
  canvas.width  = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");

  // Background
  ctx.fillStyle = graphThemeColor("--graph-bg", "#1b2127");
  ctx.fillRect(0, 0, W, H);

  // Faint vertical grid lines (8 divisions)
  ctx.strokeStyle = graphThemeColor("--graph-grid", "#35414b");
  ctx.lineWidth = 1;
  for (let gx = 1; gx < 8; gx++) {
    const x = (gx / 8) * W;
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke();
  }

  const activeAna = signalGraph.memChannels.map(ch => ({
    label: ch.label,
    color: ch.color,
    format: ch.format,
    snapshot: ch.snapshot || null,
  }));

  if (activeAna.length === 0) {
    _graphUpdateLegend([], "mgraph-legend");
    return;
  }

  // ---- Draw memory snapshot lanes ------------------------------------------
  const rowH = Math.floor(H / activeAna.length);
  activeAna.forEach((ch, ri) => {
    const yBase = ri * rowH;
    const yH    = rowH - 1;

    if (ri > 0) {
      ctx.strokeStyle = graphThemeColor("--graph-grid-strong", "#4b5863"); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(0, yBase); ctx.lineTo(W, yBase); ctx.stroke();
    }

    ctx.fillStyle = ch.color;
    ctx.font = "8px Consolas, monospace";
    ctx.fillText(ch.label, 3, yBase + 9);

    const snap = ch.snapshot;
    if (!snap || snap.length < 2) {
      ctx.fillStyle = graphThemeColor("--graph-placeholder", "#9da9b3");
      ctx.fillText("waiting…", 28, yBase + yH * 0.6);
      return;
    }

    let vMin = snap[0], vMax = snap[0];
    for (const v of snap) { if (v < vMin) vMin = v; if (v > vMax) vMax = v; }
    const vRange = vMax - vMin;
    const flat = vRange === 0;

    const fmtV = v => (ch.format === 'uint32' && v > 0xFFFF)
      ? '0x' + v.toString(16).toUpperCase()
      : v.toString();

    // Y-axis labels
    ctx.fillStyle = graphThemeColor("--graph-label", "#c0c7cd");
    ctx.font = "8px Consolas, monospace";
    if (flat) {
      ctx.fillText(`= ${fmtV(vMin)}`, 28, yBase + yH * 0.5 + 4);
    } else {
      ctx.fillText(fmtV(vMax), 28, yBase + 9);
      ctx.fillText(fmtV(vMin), 28, yBase + yH - 2);
    }

    // Waveform — flat signals are drawn centred in the lane
    ctx.strokeStyle = ch.color;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    const yMid = yBase + yH * 0.5;
    snap.forEach((v, i) => {
      const x = (i / (snap.length - 1)) * W;
      const y = flat ? yMid
        : yBase + (yH - 12) - ((v - vMin) / vRange) * (yH - 12) + 6;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });

  _graphUpdateLegend(activeAna, "mgraph-legend");
}

function _graphUpdateStepLabel(samples) {
  const el = document.getElementById("graph-step-label");
  if (!el) return;
  if (samples.length === 0) { el.textContent = ""; return; }
  el.textContent = `step ${samples[samples.length - 1].step} / ${signalGraph.windowSize}`;
}

function _graphUpdateLegend(channels, containerId) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = channels.map(ch =>
    `<div class="graph-legend-item">` +
    `<div class="graph-legend-swatch" style="background:${ch.color}"></div>` +
    `<span>${ch.label}</span></div>`
  ).join("");
}

// ---- Signal graph — memory channel management ------------------------------

function graphRequestSnapshots() {
  signalGraph.memChannels.forEach((ch, i) => {
    sendAction({
      action: "read_memory",
      addr: ch.addr,
      length: ch.count * (GRAPH_MEM_BPS[ch.format] || 4),
      tag: `graph-M${i}`,
    });
  });
}

function renderMemChannelRows() {
  const container = document.getElementById("graph-mem-channels");
  if (!container) return;
  container.innerHTML = "";
  signalGraph.memChannels.forEach((ch, i) => {
    const row = document.createElement("div");
    row.className = "graph-mem-row";
    row.dataset.index = i;

    const swatch = document.createElement("div");
    swatch.className = "graph-ch-swatch";
    swatch.style.background = ch.color;

    const lbl = document.createElement("span");
    lbl.className = "graph-ch-lbl";
    lbl.textContent = `M${i + 1}`;

    const addrInput = document.createElement("input");
    addrInput.type = "text";
    addrInput.className = "graph-ch-addr";
    addrInput.value = "0x" + ch.addr.toString(16).toUpperCase().padStart(8, "0");
    const applyAddr = () => {
      const v = parseInt(addrInput.value, 16);
      if (!isNaN(v)) {
        signalGraph.memChannels[i].addr = v >>> 0;
        addrInput.value = "0x" + (v >>> 0).toString(16).toUpperCase().padStart(8, "0");
        signalGraph.memChannels[i].snapshot = null;
        graphRequestSnapshots(); drawGraph();
      }
    };
    addrInput.addEventListener("change", applyAddr);
    addrInput.addEventListener("keydown", e => { if (e.key === "Enter") applyAddr(); });

    const cntInput = document.createElement("input");
    cntInput.type = "text";
    cntInput.className = "graph-ch-len";
    cntInput.value = ch.count;
    cntInput.title = "Number of samples";
    const applyCnt = () => {
      const v = parseInt(cntInput.value, 10);
      if (!isNaN(v) && v >= 1 && v <= 8192) {
        signalGraph.memChannels[i].count = v;
        signalGraph.memChannels[i].snapshot = null;
        graphRequestSnapshots(); drawGraph();
      }
    };
    cntInput.addEventListener("change", applyCnt);
    cntInput.addEventListener("keydown", e => { if (e.key === "Enter") applyCnt(); });

    const fmtSel = document.createElement("select");
    fmtSel.className = "graph-ch-fmt";
    ['uint8','uint16','uint32','int32'].forEach(f => {
      const opt = document.createElement("option");
      opt.value = f; opt.textContent = f;
      if (f === ch.format) opt.selected = true;
      fmtSel.appendChild(opt);
    });
    fmtSel.addEventListener("change", () => {
      signalGraph.memChannels[i].format = fmtSel.value;
      signalGraph.memChannels[i].snapshot = null;
      graphRequestSnapshots(); drawGraph();
    });

    const rm = document.createElement("span");
    rm.className = "graph-ch-remove";
    rm.textContent = "×";
    rm.addEventListener("click", () => removeMemChannel(i));

    row.append(swatch, lbl, addrInput, cntInput, fmtSel, rm);
    container.appendChild(row);
  });
}

function addMemChannel() {
  if (signalGraph.memChannels.length >= 8) return;
  const i = signalGraph.memChannels.length;
  signalGraph.memChannels.push({
    addr: 0x00010000,
    count: 64,
    format: 'uint32',
    color: GRAPH_MEM_COLORS[i % GRAPH_MEM_COLORS.length],
    label: `M${i + 1}`,
    snapshot: null,
  });
  renderMemChannelRows();
  graphRequestSnapshots();
  drawGraph();
}

function removeMemChannel(index) {
  signalGraph.memChannels.splice(index, 1);
  signalGraph.memChannels.forEach((ch, i) => { ch.label = `M${i + 1}`; });
  renderMemChannelRows();
}

// ---- Signal graph — CSV export ---------------------------------------------

function exportGraphCSV() {
  const samples = graphGetSamples();
  if (samples.length === 0) return;

  const cores = graphCoreNames(samples);
  const pinHeaders = cores.flatMap(core => ["gpo", "gpi"].flatMap(kind =>
    Array.from({ length: 20 }, (_, i) => `${cores.length > 1 ? core + "_" : ""}${kind}${i}`)));
  const leads = cores.filter(core => samples.some(s => (s.core || "") === core));
  const perifHeaders = leads.flatMap(core => ["out", "out_en", "clk"].flatMap(kind =>
    Array.from({ length: 3 }, (_, i) => `${leads.length > 1 ? core + "_" : ""}perif${i}_${kind}`)));
  const header = ["step", "mode", ...pinHeaders,
                  ...perifHeaders].join(",");

  const rows = samples.map(s => {
    const pins = cores.flatMap(core => {
      const sample = graphCoreSample(s, core);
      return ["gpo", "gpi"].flatMap(kind =>
        Array.from({ length: 20 }, (_, i) => sample ? sample[kind]?.[i] ?? 0 : ""));
    });
    const perif = leads.flatMap(core => ["perif", "perifOe", "perifClk"].flatMap(kind =>
      Array.from({ length: 3 }, (_, i) => (s.core || "") === core ? s[kind]?.[i] ?? 0 : "")));
    return [s.step, s.mode ?? "gpio", ...pins,
            ...perif].join(",");
  });

  // Append memory channel snapshots as separate blocks after the signal rows
  const memBlocks = signalGraph.memChannels.map((ch, ci) => {
    if (!ch.snapshot) return "";
    const addrHex = "0x" + ch.addr.toString(16).toUpperCase().padStart(8, "0");
    const hdr = `\n# M${ci + 1} ${addrHex} ${ch.count}×${ch.format}\nindex,value`;
    const dataRows = ch.snapshot.map((v, i) => `${i},${v}`).join("\n");
    return hdr + "\n" + dataRows;
  }).filter(Boolean).join("\n");

  const csv = [header, ...rows].join("\n") + memBlocks;
  const blob = new Blob([csv], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const now = new Date();
  const ts = now.getFullYear().toString() +
    String(now.getMonth() + 1).padStart(2, "0") +
    String(now.getDate()).padStart(2, "0") + "-" +
    String(now.getHours()).padStart(2, "0") +
    String(now.getMinutes()).padStart(2, "0") +
    String(now.getSeconds()).padStart(2, "0");
  const a = document.createElement("a");
  a.href = url;
  a.download = `pru-trace-${ts}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

// ---- Button handlers ------------------------------------------------------

btnStep.addEventListener("click", () => {
  stopRun(); stopSim();
  requestSelectedStep();
});


btnRun.addEventListener("click", () => {
  if (sharedExecution.running && !running) {
    sendAction({action:'stop_execution'});
  } else if (running) {
    stopRun();
  } else {
    startRun();
  }
});

btnReset.addEventListener("click", () => {
  stopRun(); stopSim();
  clearErrors();
  prevRegisters = new Array(32).fill("0x00000000");
  if (multiCoreMode) {
    for (const core of availableCores) mcPrevRegs[core] = mcFreshRegs();
    for (const core of executionCores()) sendAction({ action: "reset", core });
  } else {
    sendAction({ action: "reset", core: currentCore });
  }
});

btnHardReset.addEventListener("click", () => {
  stopRun(); stopSim();
  clearErrors();
  prevRegisters = new Array(32).fill("0x00000000");
  if (multiCoreMode) {
    for (const core of availableCores) mcPrevRegs[core] = mcFreshRegs();
    sendAction({ action: "hard_reset", core: executionCores()[0] });
    for (const core of executionCores().slice(1)) sendAction({ action: "get_state", core });
  } else {
    sendAction({ action: "hard_reset", core: currentCore });
  }
});

btnLoad.addEventListener("click", async () => {
  const core = editorCore;
  const workspace = editor;
  stopRun(); stopSim(); clearErrors();
  saveEditorDraft();
  const active = workspace.tabs[workspace.activeTab];
  let source = active?.content ?? workspace.draft;
  let filename = active?.path;
  const projectName = filename?.includes('/') ? filename.split('/')[0] : null;
  if (projectName && workspace.project?.project === projectName) {
    source = workspace.project.files.map(name =>
      workspace.tabs.find(tab => tab.path === `${projectName}/${name}`)?.content ?? '').join('\n');
    filename = `${projectName}/${workspace.project.files[0]}`;
  }
  // Keep this load bound to its original target and text while saves wait.
  for (const tab of workspace.tabs.filter(tab => tab.dirty)) {
    const content = tab.content;
    try {
      const res = await fetch(`/source/${tab.path}`, {method: "PUT", body: content});
      if (res.ok && tab.content === content) tab.dirty = false;
    } catch (e) { console.error(`Auto-save failed for ${tab.path}:`, e); }
  }
  renderTabs();
  if (!availableCores.includes(core)) return;
  if (core === currentCore) {
    prevRegisters = mcFreshRegs(); sourceList.innerHTML = ""; _lastSourceKey = '';
  }
  mcLastSourceKey[core] = '';
  delete coreStates[core];
  sendAction({action: "load", core, source, filename});
});

// ---- Signal graph controls -------------------------------------------------

function graphSetRecording(on) {
  signalGraph.recording = on;
  sendAction({ action: "subscribe_capture", enabled: on });
  const btn = document.getElementById("graph-rec-btn");
  const dot = document.getElementById("graph-rec-dot");
  if (btn) btn.classList.toggle("rec-on", on);
  if (dot) dot.classList.toggle("active", on);
  const uartBtn = document.getElementById("uart-record-btn");
  if (uartBtn) {
    uartBtn.classList.toggle("rec-on", on);
    uartBtn.setAttribute("aria-pressed", String(on));
    setButtonLabel(uartBtn, on ? "Stop recording" : "Record");
  }
}

document.getElementById("graph-rec-btn").addEventListener("click", () => {
  graphSetRecording(!signalGraph.recording);
});

document.getElementById("graph-clear-btn").addEventListener("click", () => {
  signalGraph.buf = new Array(signalGraph.windowSize);
  signalGraph.head = 0;
  signalGraph.fill = 0;
  const exportRow = document.getElementById("graph-export-row");
  if (exportRow) exportRow.style.display = "none";
  drawGraph();
});

document.getElementById("graph-win-sel").addEventListener("change", (e) => {
  graphResizeWindow(parseInt(e.target.value, 10));
  drawGraph();
});

document.getElementById("graph-mem-refresh-btn").addEventListener("click", () => {
  graphRequestSnapshots();
  drawGraph();
});

document.getElementById("graph-taller-btn").addEventListener("click", () => {
  if (signalGraph.heightIdx < GRAPH_HEIGHT_STEPS.length - 1) {
    signalGraph.heightIdx++;
    document.getElementById("signal-graph-canvas").closest(".graph-canvas-wrap").style.height =
      GRAPH_HEIGHT_STEPS[signalGraph.heightIdx] + "px";
    drawDigitalGraph();
  }
});

document.getElementById("graph-shorter-btn").addEventListener("click", () => {
  if (signalGraph.heightIdx > 0) {
    signalGraph.heightIdx--;
    document.getElementById("signal-graph-canvas").closest(".graph-canvas-wrap").style.height =
      GRAPH_HEIGHT_STEPS[signalGraph.heightIdx] + "px";
    drawDigitalGraph();
  }
});

document.getElementById("mgraph-taller-btn").addEventListener("click", () => {
  if (signalGraph.memHeightIdx < GRAPH_HEIGHT_STEPS.length - 1) {
    signalGraph.memHeightIdx++;
    document.getElementById("mgraph-canvas-wrap").style.height =
      GRAPH_HEIGHT_STEPS[signalGraph.memHeightIdx] + "px";
    drawMemGraph();
  }
});

document.getElementById("mgraph-shorter-btn").addEventListener("click", () => {
  if (signalGraph.memHeightIdx > 0) {
    signalGraph.memHeightIdx--;
    document.getElementById("mgraph-canvas-wrap").style.height =
      GRAPH_HEIGHT_STEPS[signalGraph.memHeightIdx] + "px";
    drawMemGraph();
  }
});

document.getElementById("graph-add-ch-btn").addEventListener("click", () => {
  addMemChannel();
});

// ---- Signal graph — drag-to-resize ------------------------------------------
(function () {
  const handle = document.getElementById("graph-resize-handle");
  const wrap   = handle.closest(".graph-canvas-wrap");
  const MIN_H  = 60;
  const MAX_H  = 1400;
  let startY, startH;

  handle.addEventListener("mousedown", (e) => {
    startY = e.clientY;
    startH = wrap.offsetHeight;
    document.body.style.cursor = "ns-resize";
    document.body.style.userSelect = "none";

    function onMove(e) {
      const newH = Math.max(MIN_H, Math.min(MAX_H, startH + (e.clientY - startY)));
      wrap.style.height = newH + "px";
      signalGraph.heightIdx = GRAPH_HEIGHT_STEPS.reduce((best, h, i) =>
        Math.abs(h - newH) < Math.abs(GRAPH_HEIGHT_STEPS[best] - newH) ? i : best, 0);
      drawDigitalGraph();
    }

    function onUp() {
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    }

    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
    e.preventDefault();
  });
}());

// ---- Memory graph — drag-to-resize ------------------------------------------
(function () {
  const handle = document.getElementById("mgraph-resize-handle");
  const wrap   = document.getElementById("mgraph-canvas-wrap");
  const MIN_H  = 60;
  const MAX_H  = 1400;
  let startY, startH;

  handle.addEventListener("mousedown", (e) => {
    startY = e.clientY;
    startH = wrap.offsetHeight;
    document.body.style.cursor = "ns-resize";
    document.body.style.userSelect = "none";

    function onMove(e) {
      const newH = Math.max(MIN_H, Math.min(MAX_H, startH + (e.clientY - startY)));
      wrap.style.height = newH + "px";
      signalGraph.memHeightIdx = GRAPH_HEIGHT_STEPS.reduce((best, h, i) =>
        Math.abs(h - newH) < Math.abs(GRAPH_HEIGHT_STEPS[best] - newH) ? i : best, 0);
      drawMemGraph();
    }

    function onUp() {
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    }

    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
    e.preventDefault();
  });
}());

document.getElementById("graph-export-btn").addEventListener("click", () => {
  exportGraphCSV();
});

// File picker
const btnFile = document.getElementById("btn-file");
const fileInput = document.getElementById("file-input");

// Dropdown populated from server's /source directory
btnFile.addEventListener("click", async () => {
  document.getElementById("_src-menu")?.remove();
  let sourceData = { files: [], lib: [], projects: {} };
  try { sourceData = await fetch("/source").then(r => r.json()); } catch (_) {}

  const allFiles = [
    ...sourceData.files,
    ...sourceData.lib.map(f => 'lib/' + f),
  ];
  if (allFiles.length === 0) { fileInput.click(); return; }

  const menu = document.createElement("div");
  menu.id = "_src-menu";
  menu.style.cssText = "position:fixed;background:var(--panel-raised);border:1px solid var(--border-strong);border-radius:6px;z-index:2000;min-width:200px;max-height:300px;overflow-y:auto;box-shadow:0 8px 24px var(--shadow);font-size:12px;";
  const rect = btnFile.getBoundingClientRect();
  menu.style.left = rect.left + "px";
  menu.style.top  = (rect.bottom + 4) + "px";

  // "Browse..." item at top — opens native file picker for .asm/.out files
  const browseItem = document.createElement("div");
  browseItem.style.cssText = "padding:6px 12px;cursor:pointer;color:var(--accent);border-bottom:1px solid var(--border);font-style:italic;";
  browseItem.textContent = "Browse file system...";
  browseItem.addEventListener("mouseover", () => browseItem.style.background = "var(--highlight)");
  browseItem.addEventListener("mouseout",  () => browseItem.style.background = "");
  browseItem.addEventListener("click", () => { menu.remove(); fileInput.click(); });
  menu.appendChild(browseItem);

  allFiles.forEach(path => {
    const item = document.createElement("div");
    item.style.cssText = "padding:6px 12px;cursor:pointer;color:var(--text);";
    item.textContent = path;
    item.addEventListener("mouseover", () => item.style.background = "var(--highlight)");
    item.addEventListener("mouseout",  () => item.style.background = "");
    item.addEventListener("click", async () => {
      menu.remove();
      const core = editorCore;
      editor.project = null;
      try {
        const text = await fetch(`/source/${path}`).then(r => r.text());
        openFileAsTab(path, text, core);
      } catch (e) { console.error(e); }
    });
    menu.appendChild(item);
  });
  document.body.appendChild(menu);
  const close = (e) => {
    if (!menu.contains(e.target) && e.target !== btnFile) {
      menu.remove(); document.removeEventListener("click", close);
    }
  };
  setTimeout(() => document.addEventListener("click", close), 0);
});

btnSaveAsm.addEventListener("click", async () => {
  saveEditorDraft();
  const workspace = editor;
  const tab = workspace.tabs[workspace.activeTab];
  if (!tab) return;
  const content = tab.content;
  try {
    const res = await fetch(`/source/${tab.path}`, {method: "PUT", body: content});
    if (res.ok) {
      if (tab.content === content) tab.dirty = false;
      renderTabs();
      flashStatus("SAVED", "reloaded");
    } else {
      const d = await res.json(); console.error("Save failed:", d.error);
    }
  } catch (e) { console.error(e); }
});

fileInput.addEventListener("change", e => {
  const file = e.target.files[0];
  if (!file) return;
  const core = editorCore;
  const reader = new FileReader();
  if (file.name.toLowerCase().endsWith('.out')) {
    reader.onload = ev => {
      if (!availableCores.includes(core)) return;
      const bytes = new Uint8Array(ev.target.result);
      const b64 = btoa(String.fromCharCode(...bytes));
      if (!sendAction({action: "load_elf", core, data: b64})) {
        showErrors(["Not connected to simulator server"]);
        return;
      }
      if (core === currentCore) {
        prevRegisters = mcFreshRegs(); sourceList.innerHTML = ""; _lastSourceKey = '';
      }
      mcLastSourceKey[core] = '';
      delete coreStates[core];
    };
    reader.readAsArrayBuffer(file);
  } else {
    reader.onload = ev => {
      editorWorkspaces[core].project = null;
      openFileAsTab(file.name, ev.target.result, core);
    };
    reader.readAsText(file);
  }
  fileInput.value = "";
});

// ---- Open Project ----------------------------------------------------------

async function openProject(projName, projFiles) {
  const core = editorCore;
  const workspace = editor;
  let manifest = null;
  try {
    const res = await fetch(`/source/${projName}/project.json`);
    if (res.ok) {
      const m = await res.json();
      if (Array.isArray(m.files)) manifest = m;
    }
  } catch (_) {}

  const asmFiles = manifest
    ? manifest.files
    : projFiles.filter(f => f.endsWith('.asm') || f.endsWith('.s')).sort();
  const incFiles = projFiles.filter(
    f => !asmFiles.includes(f) && f !== 'project.json'
  );
  const orderedFiles = [...asmFiles, ...incFiles];

  for (const fname of orderedFiles) {
    const path = `${projName}/${fname}`;
    try {
      const text = await fetch(`/source/${path}`).then(r => r.text());
      openFileAsTab(path, text, core);
    } catch (e) { console.error(`Failed to open ${path}:`, e); }
  }

  const firstAsm = workspace.tabs.findIndex(
    t => t.path.startsWith(projName + '/') &&
         (t.path.endsWith('.asm') || t.path.endsWith('.s'))
  );
  if (firstAsm >= 0) {
    workspace.activeTab = firstAsm;
    if (workspace === editor) { asmSource.value = workspace.tabs[firstAsm].content; renderTabs(); }
  }
  workspace.project = manifest ? {project: projName, files: manifest.files} : null;
}

btnOpenProject.addEventListener("click", async () => {
  document.getElementById("_proj-menu")?.remove();
  let sourceData = { files: [], lib: [], projects: {} };
  try { sourceData = await fetch("/source").then(r => r.json()); } catch (_) {}

  const projectNames = Object.keys(sourceData.projects);
  if (projectNames.length === 0) { alert("No projects found in source/"); return; }

  const menu = document.createElement("div");
  menu.id = "_proj-menu";
  menu.style.cssText = "position:fixed;background:var(--panel-raised);border:1px solid var(--border-strong);border-radius:6px;z-index:2000;min-width:200px;max-height:300px;overflow-y:auto;box-shadow:0 8px 24px var(--shadow);font-size:12px;";
  const rect = btnOpenProject.getBoundingClientRect();
  menu.style.left = rect.left + "px";
  menu.style.top  = (rect.bottom + 4) + "px";

  projectNames.forEach(projName => {
    const item = document.createElement("div");
    item.style.cssText = "padding:6px 12px;cursor:pointer;color:var(--text);";
    item.textContent = projName;
    item.addEventListener("mouseover", () => item.style.background = "var(--highlight)");
    item.addEventListener("mouseout",  () => item.style.background = "");
    item.addEventListener("click", async () => {
      menu.remove();
      await openProject(projName, sourceData.projects[projName]);
    });
    menu.appendChild(item);
  });
  document.body.appendChild(menu);
  const close = (e) => {
    if (!menu.contains(e.target) && e.target !== btnOpenProject) {
      menu.remove(); document.removeEventListener("click", close);
    }
  };
  setTimeout(() => document.addEventListener("click", close), 0);
});

// ---- Config modal ----------------------------------------------------------

btnConfig.addEventListener("click", async () => {
  configError.textContent = "";
  configTextarea.value    = "";
  try {
    const res = await fetch("/config");
    if (!res.ok) throw new Error(`Server returned ${res.status}`);
    configTextarea.value = await res.text();
    configModal.style.display = "flex";
    configTextarea.focus();
  } catch (e) {
    configError.textContent = "Could not load config: " + String(e);
  }
});

btnConfigCancel.addEventListener("click", () => {
  configModal.style.display = "none";
});

configModal.addEventListener("click", (e) => {
  if (e.target === configModal) configModal.style.display = "none";
});

btnConfigSave.addEventListener("click", async () => {
  stopRun(); stopSim();
  configError.textContent      = "";
  btnConfigSave.disabled       = true;
  setButtonLabel(btnConfigSave, "Saving...");
  try {
    const res  = await fetch("/config", { method: "PUT", body: configTextarea.value });
    const data = await res.json();
    if (data.ok) {
      configModal.style.display = "none";
      flashStatus("RELOADED", "reloaded");
      await loadCoreChoices();
      for (const core of executionCores()) sendAction({ action: "get_state", core });
      refreshMemory();
      loadRegions();
      loadClockSpeed();
    } else {
      configError.textContent = data.error || "Unknown error";
    }
  } catch (e) {
    configError.textContent = String(e);
  } finally {
    btnConfigSave.disabled    = false;
    setButtonLabel(btnConfigSave, "Save \u0026 Reload");
  }
});

// ---- IEP counter clock selector ----------------------------------------------
// Runtime only: the server applies it to the live IepTimer and never writes memory.cfg.

function showIepClock(iep) {
  const known = [...iepClockSelect.options].some(o => o.value !== 'configured' &&
    o.value !== 'custom' && Number(o.value) === iep.external_mhz);
  const custom = document.getElementById('iep-clock-custom');
  if (!document.getElementById('iep-clock-custom-form').contains(document.activeElement)) {
    iepClockSelect.value = iep.override_mhz == null ? 'configured'
      : known ? String(iep.external_mhz) : 'custom';
    custom.value = String(iep.external_mhz);
  }
  document.getElementById('iep-clock-custom-form').hidden = iepClockSelect.value !== 'custom';
  iepClockSelect.title =
    `Active ${iep.clock_mhz} MHz (${iep.core_clock ? 'core' : 'external'} source) · ` +
    `Configured ${iep.configured_mhz} MHz · External ${iep.external_mhz} MHz. Session only; memory.cfg is not changed.`;
}

iepClockSelect.addEventListener("change", () => {
  document.getElementById('iep-clock-error').hidden = true;
  const custom = iepClockSelect.value === 'custom';
  document.getElementById('iep-clock-custom-form').hidden = !custom;
  if (custom) document.getElementById('iep-clock-custom').focus();
  else sendAction({ action: 'set_iep_clock',
    mhz: iepClockSelect.value === 'configured' ? null : Number(iepClockSelect.value) });
});
document.getElementById('iep-clock-custom-form').addEventListener('submit', event => {
  event.preventDefault();
  const mhz = Number(document.getElementById('iep-clock-custom').value);
  const error = document.getElementById('iep-clock-error');
  error.hidden = true;
  if (!Number.isFinite(mhz) || mhz <= 0) {
    error.textContent = 'Enter a finite positive IEP rate in MHz';
    error.hidden = false;
    return;
  }
  sendAction({ action: 'set_iep_clock', mhz });
});
// ---- end IEP counter clock selector ----

// ---- Clock configuration ----------------------------------------------------
async function loadClockSpeed() {
  try {
    const res = await fetch("/config/clock_speed");
    if (!res.ok) throw new Error(`Clock settings: ${res.status}`);
    clockState = await res.json();
    updateCoresControl();
  } catch (error) { showErrors([String(error)]); }
}
loadClockSpeed();

// A reload (clock or processor change) clears every loaded program: drop the cached
// per-core views and ask the server for fresh ones.
async function refreshAfterReload() {
  for (const core of availableCores) { delete coreStates[core]; mcLastSourceKey[core] = ''; }
  _lastSourceKey = ''; sourceList.replaceChildren();
  document.querySelectorAll('.core-extra-pane .source-list').forEach(list => list.replaceChildren());
  graphSetRecording(false); graphResizeWindow(signalGraph.windowSize); drawGraph();
  flashStatus('RELOADED — reload programs', 'reloaded');
  refreshMemory(); refreshMemory2(); loadRegions();
  sendAction({action:'device_discover'});
  for (const core of availableCores) sendAction({action:'get_state',core});
  await loadClockSpeed();
}

async function setClockDirect(mhz) {
  if (running || simRunning || runPending !== null || clockChanging) return;
  if (coreSelection.used.length === 0) return;
  if (mhz === clockState.mhz) return;
  clockChanging = true; updateCoresControl();
  try {
    const res = await fetch('/config/clock_speed', { method: 'PUT',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({mhz}) });
    const result = await res.json();
    if (!res.ok || !result.ok) throw new Error(result.error || 'Could not set the clock');
    await refreshAfterReload();
  } catch (error) { showErrors([String(error)]); }
  finally { clockChanging = false; updateCoresControl(); }
}

// ---- Processor selector -------------------------------------------------------
function showProcessor(name, choices) {
  const select = document.getElementById('processor-select');
  if (!select) return;
  const names = choices || [...select.options].map(option => option.value);
  if (!names.includes(name)) names.push(name);
  if (choices || select.options.length !== names.length) {
    select.replaceChildren(...names.map(value => {
      const option = document.createElement('option');
      option.value = value; option.textContent = value;
      return option;
    }));
  }
  select.value = name;
  select.dataset.current = name;
  select.hidden = false;
  syncProcessorEnabled();
}

// The processor switch reloads the simulator: not while it runs or a switch is in flight.
function syncProcessorEnabled() {
  const select = document.getElementById('processor-select');
  if (select) select.disabled = processorChanging || running || simRunning || sharedExecution.running;
}

async function loadProcessor() {
  try {
    const res = await fetch('/config/processor');
    if (!res.ok) throw new Error(`Processor settings: ${res.status}`);
    const info = await res.json();
    showProcessor(info.processor, info.choices);
  } catch (error) { showErrors([String(error)]); }
}

async function setProcessor(name) {
  const select = document.getElementById('processor-select');
  const previous = select.dataset.current;
  if (name === previous || processorChanging) return;
  if (running || simRunning || sharedExecution.running) { select.value = previous; return; }
  if (!confirm(`Switching to ${name} reloads the simulator and clears loaded programs. Continue?`)) {
    select.value = previous; return;
  }
  processorChanging = true; updateCoresControl();
  let switched = false;
  try {
    const res = await fetch('/config/processor', { method: 'PUT',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({processor: name}) });
    const result = await res.json();
    if (!res.ok || !result.ok) throw new Error(result.error || 'Could not set the processor');
    switched = true;
    showProcessor(result.processor, result.choices);
    // The core set can differ per processor: rebuild the deck, panes and I/O blocks.
    await loadCoreChoices();
    await refreshAfterReload();
  } catch (error) {
    // The server already switched once the PUT succeeded: keep showing it.
    if (!switched) select.value = previous;
    showErrors([String(error)]);
  } finally { processorChanging = false; syncProcessorEnabled(); updateCoresControl(); }
}

document.getElementById('processor-select')?.addEventListener('change', event => setProcessor(event.target.value));
loadProcessor();

// ---- Help modal ------------------------------------------------------------
const btnHelp      = document.getElementById("btn-help");
const helpModal    = document.getElementById("help-modal");
const btnHelpClose = document.getElementById("btn-help-close");

function openHelp()  { helpModal.style.display = "flex"; }
function closeHelp() { helpModal.style.display = "none"; }

btnHelp.addEventListener("click", openHelp);
btnHelpClose.addEventListener("click", closeHelp);
helpModal.addEventListener("click", e => { if (e.target === helpModal) closeHelp(); });

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (helpModal.style.display === "flex") { closeHelp(); return; }
    if (configModal.style.display === "flex") { configModal.style.display = "none"; }
  }
});

// ---- Run mode -------------------------------------------------------------

function startRun() {
  if (running || clockChanging || !ws || ws.readyState !== WebSocket.OPEN || (sharedExecution.running && !sharedExecution.owner)) return;
  stopSim();
  running = true;
  executionStartPending = ++runSequence;
  sendAction({action:'start_execution',mode:'run',request_id:executionStartPending});
  setButtonLabel(btnRun, "Stop");
  btnRun.classList.add("btn-reset");
  btnRun.classList.remove("btn-run");
  runInterval = setInterval(() => {
    // Device chunks can take longer than this timer interval. Wait for the
    // final state of our chunk so Run and Stop never build up a command queue.
    if (executionStartPending !== null || runPending !== null || !ws || ws.readyState !== WebSocket.OPEN) return;
    const run_id = ++runSequence;
    runPending = run_id;
    // While recording, the server samples the graph inside its run loop and
    // ships the batch as a "capture" message (per instruction in perif mode,
    // 100:1 otherwise). The chunk size no longer sets the sample rate, so it
    // stays at the fast 1000.
    const capture = signalGraph.recording;
    const max_steps = 1000;
    if (multiCoreMode) {
      sendAction({ action: "run_multicore", core: executionCores()[0],
                   partners: executionCores().slice(1), max_steps, capture, run_id, stride: captureStride, managed:true });
    } else {
      sendAction({ action: "run", core: currentCore, max_steps, capture, run_id, stride: captureStride, managed:true });
    }
  }, 10);
  updateCoresControl();
}

function stopRun(notify = true) {
  if (!running) return;
  running = false;
  executionStartPending = null;
  if (notify) sendAction({action:'stop_execution'});
  setButtonLabel(btnRun, "Run");
  btnRun.classList.add("btn-run");
  btnRun.classList.remove("btn-reset");
  if (runInterval !== null) {
    clearInterval(runInterval);
    runInterval = null;
  }
  updateCoresControl();
}

function startSim() {
  if (clockChanging || !ws || ws.readyState !== WebSocket.OPEN || (sharedExecution.running && !sharedExecution.owner)) return;
  stopRun();
  simRunning = true;
  executionStartPending = ++runSequence;
  sendAction({action:'start_execution',mode:'sim',request_id:executionStartPending});
  setButtonLabel(btnSim, "Stop SIM");
  btnSim.classList.add("btn-reset");
  btnSim.classList.remove("btn-sim");
  const ms = Math.round((parseFloat(simIntervalInput.value) || 1.0) * 1000);
  simTimer = setInterval(() => {
    requestSelectedStep();
  }, ms);
  updateCoresControl();
}

function stopSim(notify = true) {
  if (!simRunning) return;
  simRunning = false;
  executionStartPending = null;
  if (notify) sendAction({action:'stop_execution'});
  setButtonLabel(btnSim, "SIM");
  btnSim.classList.remove("btn-reset");
  btnSim.classList.add("btn-sim");
  if (simTimer !== null) {
    clearInterval(simTimer);
    simTimer = null;
  }
  updateCoresControl();
}

btnSim.addEventListener("click", () => {
  if (sharedExecution.running && !simRunning) sendAction({action:'stop_execution'});
  else if (simRunning) { stopSim(); } else { startSim(); }
});

// ---- GPI pin click --------------------------------------------------------

function handleGpiClick(pinIndex, pinEl, core) {
  // Toggle: determine current state from CSS class
  const isHigh = pinEl.classList.contains("high");
  const newVal = isHigh ? 0 : 1;
  sendAction({ action: "set_input", core, pin: pinIndex, value: newVal });
}

// ---- Loopback strips (one per PRU block) ------------------------------------

function syncGpioLoopback(io, core) {
  const mask = io.gpio_loopback_mask || 0;
  document.querySelectorAll(`#io-block-${core} .lb-btn`).forEach(button => {
    const groupMask = 0xF << (Number(button.dataset.group) * 4);
    button.classList.toggle('active', (mask & groupMask) === groupMask);
  });
}

function onLoopbackToggle(btn) {
  const core = btn.dataset.core;
  const group = parseInt(btn.dataset.group, 10);
  const enabled = !btn.classList.contains('active');
  btn.classList.toggle('active', enabled);
  sendAction({ action: 'set_loopback', core, group, enabled });
  sendAction({ action: 'get_state', core });
}

function sendDeviceAction(action) {
  clearDeviceError();
  sendAction(action);
}

function deviceNumberValue(id) {
  const input = document.getElementById(id);
  if (!input || !input.checkValidity()) {
    input?.reportValidity();
    return null;
  }
  return input.valueAsNumber;
}

function populateSsiPresets(profiles) {
  const select = document.getElementById('ssi-preset');
  const presets = profiles && profiles.ssi_encoder && profiles.ssi_encoder.presets;
  if (!select || !presets) return;
  ssiPresets = presets;
  while (select.options.length > 1) select.remove(1);
  for (const name of Object.keys(presets)) {
    const option = document.createElement('option');
    option.value = name;
    option.textContent = name;
    select.appendChild(option);
  }
}

document.getElementById('ssi-preset')?.addEventListener('change', event => {
  const preset = ssiPresets[event.target.value];
  if (!preset) return;
  document.getElementById('ssi-resolution').value = String(preset.resolution);
  document.getElementById('ssi-error-bits').value = String(preset.error_bits);
  document.getElementById('ssi-encoding').value = preset.encoding;
});

function readSsiFrameConfig() {
  const positionInput = document.getElementById('ssi-position');
  const errorBitsInput = document.getElementById('ssi-error-bits');
  const errorValueInput = document.getElementById('ssi-error-value');
  for (const input of [positionInput, errorBitsInput, errorValueInput]) input.setCustomValidity('');
  const resolution = deviceNumberValue('ssi-resolution');
  const errorBits = deviceNumberValue('ssi-error-bits');
  if (resolution === null || errorBits === null) return null;
  const positionBits = resolution - errorBits;
  if (positionBits < 1) {
    errorBitsInput.setCustomValidity('Error bits must leave at least one position bit.');
    errorBitsInput.reportValidity();
    return null;
  }
  for (const [input, bits, label] of [[positionInput, positionBits, 'Position'],
                                      [errorValueInput, errorBits, 'Error value']]) {
    if (!input.checkValidity()) { input.reportValidity(); return null; }
    if (!Number.isSafeInteger(input.valueAsNumber) || input.valueAsNumber > ssiFieldMax(bits)) {
      input.setCustomValidity(`${label} must be a whole number from 0 to ${ssiFieldMax(bits)}.`);
      input.reportValidity();
      return null;
    }
  }
  return {
    preset: document.getElementById('ssi-preset').value || null,
    position: positionInput.valueAsNumber,
    resolution,
    position_bits: positionBits,
    error_bits: errorBits,
    error_value: errorValueInput.valueAsNumber,
    encoding: document.getElementById('ssi-encoding').value,
  };
}

document.getElementById('ssi-attach-button')?.addEventListener('click', () => {
  const nameInput = document.getElementById('ssi-device-name');
  if (!nameInput.checkValidity()) { nameInput.reportValidity(); return; }
  const clockPin = deviceNumberValue('ssi-clock-pin');
  const dataPin = deviceNumberValue('ssi-data-pin');
  if (clockPin === null || dataPin === null) return;
  const config = readSsiFrameConfig();
  if (!config) return;
  sendDeviceAction({
    action: 'device_attach',
    core: devicePanelCore,
    profile: 'ssi_encoder',
    config: { ...config, name: nameInput.value.trim(), clock_pin: clockPin, data_pin: dataPin },
  });
});

document.getElementById('tca-attach-button')?.addEventListener('click', () => {
  const nameInput = document.getElementById('tca-device-name');
  const addressInput = document.getElementById('tca-address');
  const address = parseI2CAddress(addressInput.value);
  addressInput.setCustomValidity(address === null ? 'Enter a 7-bit address such as 0x23 (0-127).' : '');
  if (!nameInput.checkValidity()) { nameInput.reportValidity(); return; }
  if (address === null) { addressInput.reportValidity(); return; }
  const sclPin = deviceNumberValue('tca-scl-pin');
  const sdaPin = deviceNumberValue('tca-sda-pin');
  if (sclPin === null || sdaPin === null) return;
  sendDeviceAction({
    action: 'device_attach',
    core: devicePanelCore,
    profile: 'tca9538',
    config: { name: nameInput.value.trim(), address, scl_pin: sclPin, sda_pin: sdaPin },
  });
});

document.getElementById('tca-detach-button')?.addEventListener('click', event => {
  const name = event.currentTarget.dataset.name;
  if (name) sendDeviceAction({ action: 'device_detach', core: devicePanelCore, name });
});

document.getElementById('ssi-device-list')?.addEventListener('click', event => {
  const button = event.target.closest('button[data-device-action]');
  if (!button) return;
  const name = button.dataset.name;
  if (button.dataset.deviceAction === 'detach') {
    sendDeviceAction({ action: 'device_detach', core: devicePanelCore, name });
    return;
  }
  const field = button.dataset.deviceAction === 'set-error' ? 'error' : 'position';
  const row = button.closest('.runtime-device-row');
  const input = row && row.querySelector(`input[data-${field}]`);
  if (!input || !input.checkValidity()) {
    input?.reportValidity();
    return;
  }
  sendDeviceAction({
    action: `ssi_set_${field}`,
    core: devicePanelCore,
    name,
    [field]: input.valueAsNumber,
  });
  input.dataset.pending = String(input.valueAsNumber);
  input.dataset.dirty = 'true';
});

// ---- Memory panel ---------------------------------------------------------

const memAddrInput = document.getElementById("mem-addr-input");
const memLenInput = document.getElementById("mem-len-input");
const btnMemRefresh = document.getElementById("btn-mem-refresh");
const memAutoRefreshBox = document.getElementById("mem-auto-refresh");
const memGrid = document.getElementById("mem-grid");

let prevMemData = [];
let memBaseAddr = 0;
let memFormat = "32b";
let memMsbFirst = false;
let regionMap = {};  // name -> base address
let memAutoRefresh = false;
let _memAutoLastFetch = 0;

// ---- Memory panel 2 -------------------------------------------------------
const memAddrInput2  = document.getElementById("mem-addr-input-2");
const memLenInput2   = document.getElementById("mem-len-input-2");
const btnMemRefresh2 = document.getElementById("btn-mem-refresh-2");
const memAutoRefreshBox2 = document.getElementById("mem-auto-refresh-2");
const memGrid2       = document.getElementById("mem-grid-2");

let prevMemData2 = [];
let memBaseAddr2 = 0x00010000;  // default: Shared RAM (C28)
let memFormat2   = "32b";
let memMsbFirst2 = false;
let memAutoRefresh2 = false;
let _memAutoLastFetch2 = 0;

// Auto-refresh: throttled trigger on every simulation "state" update (near
// real-time while stepping/running), plus a 1 s floor interval that catches
// changes with no accompanying state message (Fill, writes from the other
// panel, config reload, UART/perif injection).
const MEM_AUTO_THROTTLE_MS = 300;

function memAutoOnStateChange() {
  const now = Date.now();
  if (memAutoRefresh && now - _memAutoLastFetch >= MEM_AUTO_THROTTLE_MS) {
    _memAutoLastFetch = now;
    refreshMemory();
  }
  if (memAutoRefresh2 && now - _memAutoLastFetch2 >= MEM_AUTO_THROTTLE_MS) {
    _memAutoLastFetch2 = now;
    refreshMemory2();
  }
}

setInterval(() => {
  const now = Date.now();
  if (memAutoRefresh && now - _memAutoLastFetch >= 1000) {
    _memAutoLastFetch = now;
    refreshMemory();
  }
  if (memAutoRefresh2 && now - _memAutoLastFetch2 >= 1000) {
    _memAutoLastFetch2 = now;
    refreshMemory2();
  }
}, 1000);

memAutoRefreshBox.addEventListener("change", () => {
  memAutoRefresh = memAutoRefreshBox.checked;
  if (memAutoRefresh) { _memAutoLastFetch = Date.now(); refreshMemory(); }
});

memAutoRefreshBox2.addEventListener("change", () => {
  memAutoRefresh2 = memAutoRefreshBox2.checked;
  if (memAutoRefresh2) { _memAutoLastFetch2 = Date.now(); refreshMemory2(); }
});

btnMemRefresh2.addEventListener("click", refreshMemory2);
memAddrInput2.addEventListener("keydown", (e) => { if (e.key === "Enter") refreshMemory2(); });
memAddrInput2.addEventListener("change", refreshMemory2);

document.getElementById("mem-fmt-group-2").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-fmt]");
  if (!btn) return;
  memFormat2 = btn.dataset.fmt;
  document.querySelectorAll("#mem-fmt-group-2 button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  if (prevMemData2.length > 0) renderMemory2({ tag: "mem2", addr: memBaseAddr2, data: prevMemData2 });
});

document.getElementById("mem-end-group-2").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-end]");
  if (!btn) return;
  memMsbFirst2 = btn.dataset.end === "msb";
  document.querySelectorAll("#mem-end-group-2 button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  if (prevMemData2.length > 0) renderMemory2({ tag: "mem2", addr: memBaseAddr2, data: prevMemData2 });
});

function refreshMemory2() {
  const raw = memAddrInput2.value.trim();
  let addr;
  if (regionMap[raw] !== undefined) {
    addr = regionMap[raw];
    memAddrInput2.value = "0x" + addr.toString(16).padStart(8, "0").toUpperCase();
  } else {
    addr = parseInt(raw, 16) || parseInt(raw, 10) || 0x00010000;
  }
  const length = parseInt(memLenInput2.value, 10) || 1024;
  sendAction({ action: "read_memory", addr, length, tag: "mem2" });
}

function renderMemory2(msg) {
  const addr = msg.addr;
  const data = msg.data;
  memBaseAddr2 = addr;

  const { wordSize, wordsPerRow } = MEM_FORMATS[memFormat2];
  const bytesPerRow = wordSize * wordsPerRow;

  memGrid2.innerHTML = "";
  memGrid2.style.gridTemplateColumns = `80px repeat(${wordsPerRow}, 1fr)`;

  for (let row = 0; row < data.length; row += bytesPerRow) {
    const addrEl = document.createElement("div");
    addrEl.className = "mem-addr";
    addrEl.textContent = "0x" + (addr + row).toString(16).padStart(8, "0").toUpperCase();
    memGrid2.appendChild(addrEl);

    for (let w = 0; w < wordsPerRow; w++) {
      const byteIdx = row + w * wordSize;
      const wordEl = document.createElement("div");
      wordEl.className = "mem-byte";

      const value = assembleBytes2(data, byteIdx, wordSize);
      if (value !== null) {
        wordEl.textContent = fmtWord(value, memFormat2);
        wordEl.dataset.offset = byteIdx;

        let changed = false;
        for (let k = 0; k < wordSize; k++) {
          if (byteIdx + k < prevMemData2.length && prevMemData2[byteIdx + k] !== data[byteIdx + k]) {
            changed = true; break;
          }
        }
        if (changed) wordEl.classList.add("changed");

        if (memFormat2 !== "bin") {
          wordEl.addEventListener("dblclick", () => editWord2(wordEl, addr + byteIdx, wordSize));
        }
      } else {
        wordEl.textContent = "--".repeat(Math.min(wordSize, 4));
      }
      memGrid2.appendChild(wordEl);
    }
  }

  prevMemData2 = [...data];
}

function assembleBytes2(data, offset, wordSize) {
  if (offset + wordSize > data.length) return null;
  let v = 0;
  if (memMsbFirst2) {
    for (let i = 0; i < wordSize; i++) v = ((v << 8) | data[offset + i]) >>> 0;
  } else {
    for (let i = 0; i < wordSize; i++) v = (v | (data[offset + i] << (8 * i))) >>> 0;
  }
  return v;
}

function editWord2(el, absoluteAddr, wordSize) {
  const maxLen = wordSize * 2;
  const oldVal = el.textContent;
  const input = document.createElement("input");
  input.style.cssText = `width:${Math.max(56, maxLen * 8)}px;font-size:13px;text-align:center;background:var(--panel-inset);color:var(--text);border:1px solid var(--accent);padding:0;font-family:inherit;`;
  input.value = oldVal;
  input.maxLength = maxLen;
  el.textContent = "";
  el.appendChild(input);
  input.focus();
  input.select();

  const maxVal = wordSize === 4 ? 0xFFFFFFFF : (Math.pow(2, wordSize * 8) - 1);

  const commit = () => {
    const newVal = parseInt(input.value, 16);
    if (!isNaN(newVal) && newVal >= 0 && newVal <= maxVal) {
      const bytes = [];
      if (memMsbFirst2) {
        for (let i = wordSize - 1; i >= 0; i--) bytes.push((newVal >>> (8 * i)) & 0xFF);
      } else {
        for (let i = 0; i < wordSize; i++) bytes.push((newVal >>> (8 * i)) & 0xFF);
      }
      sendAction({ action: "write_memory", addr: absoluteAddr, data: bytes });
    }
    el.textContent = !isNaN(newVal) ? fmtWord(newVal >>> 0, memFormat2) : oldVal;
    setTimeout(refreshMemory2, 100);
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") commit();
    if (e.key === "Escape") { el.textContent = oldVal; }
  });
  input.addEventListener("blur", commit);
}

// ---- Memory fill modal ----------------------------------------------------

const fillModal      = document.getElementById("fill-modal");
const fillAddrInput  = document.getElementById("fill-addr");
const fillLenInput   = document.getElementById("fill-len");
const fillErrEl      = document.getElementById("fill-error");
const fillPatternVal = document.getElementById("fill-pattern-val");
const fillSeqStart   = document.getElementById("fill-seq-start");
const fillSeqStep    = document.getElementById("fill-seq-step");
const fillWaveAmp    = document.getElementById("fill-wave-amp");
const fillWaveCycles = document.getElementById("fill-wave-cycles");
const fillWaveOffset = document.getElementById("fill-wave-offset");
const fillWaveSigned = document.getElementById("fill-wave-signed");
const fillWaveCanvas = document.getElementById("fill-wave-preview");
let fillFmt   = "byte";
let fillWtype = "sine";

function parseHexOrDec(s) {
  s = (s || "").trim();
  return (s.startsWith("0x") || s.startsWith("0X")) ? parseInt(s, 16) : parseInt(s, 10);
}

function drawWavePreview() {
  const W       = fillWaveCanvas.offsetWidth || 420;
  const LABEL_H = 16;   // bottom: x-axis labels
  const Y_MAR   = 52;   // left: y-axis labels
  const H       = 60 + LABEL_H;
  const WAVE_W  = W - Y_MAR;
  const WAVE_H  = H - LABEL_H;
  const midY    = WAVE_H / 2;
  const yTopPx  = 5;
  const yBotPx  = WAVE_H - 5;

  fillWaveCanvas.width  = W;
  fillWaveCanvas.height = H;

  const ctx = fillWaveCanvas.getContext("2d");
  ctx.fillStyle = graphThemeColor("--graph-bg", "#1b2127");
  ctx.fillRect(0, 0, W, H);

  // ---- Compute y range from current parameters ----------------------------
  const amp      = parseHexOrDec(fillWaveAmp.value)    || 0x7FFF;
  const dc       = parseHexOrDec(fillWaveOffset.value) || 0;
  const signed   = fillWaveSigned.checked;
  const elemSize = {"byte": 1, "16b": 2, "32b": 4}[fillFmt] || 1;
  const bits     = elemSize * 8;
  const mask     = bits >= 32 ? 0xFFFFFFFF : (1 << bits) - 1;
  let yMax, yMin;
  if (signed) {
    yMax = Math.min(dc + amp,  (1 << (bits - 1)) - 1);
    yMin = Math.max(dc - amp, -(1 << (bits - 1)));
  } else {
    yMax = Math.min(dc + amp, mask);
    yMin = Math.max(dc, 0);
  }
  const yMid = Math.round((yMax + yMin) / 2);

  function fmtYLabel(v) {
    if (v < 0) return "-0x" + (-v).toString(16).toUpperCase();
    return "0x" + v.toString(16).toUpperCase();
  }

  // ---- Y reference lines --------------------------------------------------
  ctx.lineWidth = 1;
  for (const [py, bright] of [[yTopPx, false], [midY, true], [yBotPx, false]]) {
    ctx.strokeStyle = bright ? graphThemeColor("--graph-grid-strong", "#4b5863") : graphThemeColor("--graph-grid", "#35414b");
    ctx.beginPath(); ctx.moveTo(Y_MAR, py); ctx.lineTo(W, py); ctx.stroke();
  }

  // ---- Y-axis labels -------------------------------------------------------
  ctx.font      = "9px Consolas, monospace";
  ctx.fillStyle = graphThemeColor("--graph-label", "#c0c7cd");
  ctx.textAlign = "right";
  ctx.fillText(fmtYLabel(yMax), Y_MAR - 4, yTopPx + 4);
  ctx.fillText(fmtYLabel(yMid), Y_MAR - 4, midY   + 3);
  ctx.fillText(fmtYLabel(yMin), Y_MAR - 4, yBotPx + 4);

  // ---- Waveform -----------------------------------------------------------
  const cycles = parseFloat(fillWaveCycles.value) || 1;
  ctx.strokeStyle = graphThemeColor("--graph-wave", "#ff7c84");
  ctx.lineWidth   = 1.5;
  ctx.beginPath();
  for (let xi = 0; xi < WAVE_W; xi++) {
    const t = (xi / WAVE_W) * cycles * 2 * Math.PI;
    let y;
    if      (fillWtype === "sine")     y = Math.sin(t);
    else if (fillWtype === "square")   y = Math.sin(t) >= 0 ? 1 : -1;
    else if (fillWtype === "triangle") y = 2/Math.PI * Math.asin(Math.sin(t));
    else                               y = 2*((t/(2*Math.PI)) % 1.0) - 1.0;
    const py = midY - y * (midY - yTopPx);
    xi === 0 ? ctx.moveTo(Y_MAR + xi, py) : ctx.lineTo(Y_MAR + xi, py);
  }
  ctx.stroke();

  // ---- X-axis: sample-index labels ----------------------------------------
  const len    = parseInt(fillLenInput.value, 10) || 256;
  const nElems = Math.max(1, Math.floor(len / elemSize));
  const nTicks = 5;

  ctx.font      = "9px Consolas, monospace";
  ctx.fillStyle = graphThemeColor("--graph-label", "#c0c7cd");
  for (let i = 0; i <= nTicks; i++) {
    const frac  = i / nTicks;
    const px    = Y_MAR + Math.round(frac * WAVE_W);
    const label = Math.round(frac * nElems).toString();

    ctx.strokeStyle = graphThemeColor("--graph-grid-strong", "#4b5863");
    ctx.lineWidth   = 1;
    ctx.beginPath(); ctx.moveTo(px + 0.5, WAVE_H); ctx.lineTo(px + 0.5, WAVE_H + 3); ctx.stroke();

    ctx.textAlign = i === 0 ? "left" : i === nTicks ? "right" : "center";
    ctx.fillText(label, px, H - 2);
  }
}

function openFillModal(addr, len) {
  fillAddrInput.value   = addr;
  fillLenInput.value    = len;
  fillErrEl.textContent = "";
  fillModal.style.display = "flex";
  if (document.querySelector(".fill-tab-btn.active")?.dataset.tab === "waveform") {
    setTimeout(drawWavePreview, 0);
  }
}

function sendFill() {
  const addr = parseHexOrDec(fillAddrInput.value);
  const len  = parseInt(fillLenInput.value, 10);
  if (isNaN(addr) || isNaN(len) || len <= 0) {
    fillErrEl.textContent = "Invalid address or length"; return;
  }
  fillErrEl.textContent = "";
  const activeTab = document.querySelector(".fill-tab-btn.active").dataset.tab;
  const msg = { action: "fill_memory", core: currentCore,
                addr, length: len, mode: activeTab, fmt: fillFmt };
  if (activeTab === "pattern") {
    msg.value = fillPatternVal.value.trim();
  } else if (activeTab === "sequence") {
    msg.start = fillSeqStart.value.trim();
    msg.step  = fillSeqStep.value.trim();
  } else {
    msg.wtype     = fillWtype;
    msg.amplitude = fillWaveAmp.value.trim();
    msg.cycles    = parseFloat(fillWaveCycles.value) || 1;
    msg.dc_offset = fillWaveOffset.value.trim();
    msg.signed    = fillWaveSigned.checked;
  }
  sendAction(msg);
  fillModal.style.display = "none";
}

// Tab switching
document.querySelectorAll(".fill-tab-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".fill-tab-btn").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".fill-tab-pane").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("fill-tab-" + btn.dataset.tab).classList.add("active");
    if (btn.dataset.tab === "waveform") setTimeout(drawWavePreview, 0);
  });
});

// Format group
document.querySelectorAll("#fill-fmt-group button").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#fill-fmt-group button").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    fillFmt = btn.dataset.fmt;
  });
});

// Waveform type group
document.querySelectorAll("#fill-wave-type-group button").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#fill-wave-type-group button").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    fillWtype = btn.dataset.wtype;
    drawWavePreview();
  });
});
fillWaveCycles.addEventListener("input",  drawWavePreview);
fillWaveAmp   .addEventListener("input",  drawWavePreview);
fillWaveOffset.addEventListener("input",  drawWavePreview);
fillWaveSigned.addEventListener("change", drawWavePreview);
fillLenInput.addEventListener("input", () => {
  if (document.querySelector(".fill-tab-btn.active")?.dataset.tab === "waveform") drawWavePreview();
});
document.querySelectorAll("#fill-fmt-group button").forEach(btn => {
  btn.addEventListener("click", () => {
    if (document.querySelector(".fill-tab-btn.active")?.dataset.tab === "waveform") drawWavePreview();
  });
});

// Button wiring
document.getElementById("btn-mem-fill")  .addEventListener("click", () =>
  openFillModal(memAddrInput.value, memLenInput.value));
document.getElementById("btn-mem-fill-2").addEventListener("click", () =>
  openFillModal(memAddrInput2.value, memLenInput2.value));
document.getElementById("btn-fill-apply") .addEventListener("click", sendFill);
document.getElementById("btn-fill-cancel").addEventListener("click", () =>
  { fillModal.style.display = "none"; });
fillModal.addEventListener("click", e => {
  if (e.target === fillModal) fillModal.style.display = "none";
});

// ---------------------------------------------------------------------------

btnMemRefresh.addEventListener("click", refreshMemory);
memAddrInput.addEventListener("keydown", (e) => { if (e.key === "Enter") refreshMemory(); });
memAddrInput.addEventListener("change", refreshMemory);

document.getElementById("mem-fmt-group").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-fmt]");
  if (!btn) return;
  memFormat = btn.dataset.fmt;
  document.querySelectorAll("#mem-fmt-group button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  if (prevMemData.length > 0) renderMemory({ addr: memBaseAddr, data: prevMemData });
});

document.getElementById("mem-end-group").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-end]");
  if (!btn) return;
  memMsbFirst = btn.dataset.end === "msb";
  document.querySelectorAll("#mem-end-group button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  if (prevMemData.length > 0) renderMemory({ addr: memBaseAddr, data: prevMemData });
});

function refreshMemory() {
  const raw = memAddrInput.value.trim();
  let addr;
  if (regionMap[raw] !== undefined) {
    addr = regionMap[raw];
    memAddrInput.value = "0x" + addr.toString(16).padStart(8, "0").toUpperCase();
  } else {
    addr = parseInt(raw, 16) || parseInt(raw, 10) || 0;
  }
  const length = parseInt(memLenInput.value, 10) || 1024;
  sendAction({ action: "read_memory", addr, length, tag: "mem1" });
}

async function loadRegions() {
  try {
    const res = await fetch("/regions");
    const regions = await res.json();
    regionMap = {};
    const dl = document.getElementById("mem-region-list");
    const dl2 = document.getElementById("mem-region-list-2");
    dl.innerHTML = "";
    dl2.innerHTML = "";
    regions.forEach(r => {
      regionMap[r.name] = r.base;
      [dl, dl2].forEach(list => {
        const opt = document.createElement("option");
        opt.value = r.name;
        list.appendChild(opt);
      });
    });
  } catch (_) {}
}

const MEM_FORMATS = {
  "bin":  { wordSize: 1, wordsPerRow: 8  },
  "byte": { wordSize: 1, wordsPerRow: 16 },
  "16b":  { wordSize: 2, wordsPerRow: 8  },
  "24b":  { wordSize: 3, wordsPerRow: 4  },
  "32b":  { wordSize: 4, wordsPerRow: 4  },
};

function fmtWord(value, fmt) {
  if (fmt === "bin")  return value.toString(2).padStart(8, "0");
  if (fmt === "byte") return value.toString(16).padStart(2, "0").toUpperCase();
  if (fmt === "16b")  return value.toString(16).padStart(4, "0").toUpperCase();
  if (fmt === "24b")  return value.toString(16).padStart(6, "0").toUpperCase();
  return value.toString(16).padStart(8, "0").toUpperCase();
}

function assembleBytes(data, offset, wordSize) {
  if (offset + wordSize > data.length) return null;
  let v = 0;
  if (memMsbFirst) {
    for (let i = 0; i < wordSize; i++) v = ((v << 8) | data[offset + i]) >>> 0;
  } else {
    for (let i = 0; i < wordSize; i++) v = (v | (data[offset + i] << (8 * i))) >>> 0;
  }
  return v;
}

function renderMemory(msg) {
  const addr = msg.addr;
  const data = msg.data;
  memBaseAddr = addr;

  const { wordSize, wordsPerRow } = MEM_FORMATS[memFormat];
  const bytesPerRow = wordSize * wordsPerRow;

  memGrid.innerHTML = "";
  memGrid.style.gridTemplateColumns = `80px repeat(${wordsPerRow}, 1fr)`;

  for (let row = 0; row < data.length; row += bytesPerRow) {
    const addrEl = document.createElement("div");
    addrEl.className = "mem-addr";
    addrEl.textContent = "0x" + (addr + row).toString(16).padStart(8, "0").toUpperCase();
    memGrid.appendChild(addrEl);

    for (let w = 0; w < wordsPerRow; w++) {
      const byteIdx = row + w * wordSize;
      const wordEl = document.createElement("div");
      wordEl.className = "mem-byte";

      const value = assembleBytes(data, byteIdx, wordSize);
      if (value !== null) {
        wordEl.textContent = fmtWord(value, memFormat);
        wordEl.dataset.offset = byteIdx;

        let changed = false;
        for (let k = 0; k < wordSize; k++) {
          if (byteIdx + k < prevMemData.length && prevMemData[byteIdx + k] !== data[byteIdx + k]) {
            changed = true; break;
          }
        }
        if (changed) wordEl.classList.add("changed");

        if (memFormat !== "bin") {
          wordEl.addEventListener("dblclick", () => editWord(wordEl, addr + byteIdx, wordSize));
        }
      } else {
        wordEl.textContent = "--".repeat(Math.min(wordSize, 4));
      }
      memGrid.appendChild(wordEl);
    }
  }

  prevMemData = [...data];
}

function editWord(el, absoluteAddr, wordSize) {
  const maxLen = wordSize * 2;
  const oldVal = el.textContent;
  const input = document.createElement("input");
  input.style.cssText = `width:80px;font-size:13px;text-align:center;background:var(--panel-inset);color:var(--text);border:1px solid var(--accent);padding:0;font-family:inherit;`;
  input.value = oldVal;
  input.maxLength = maxLen;
  el.textContent = "";
  el.appendChild(input);
  input.focus();
  input.select();

  const maxVal = wordSize === 4 ? 0xFFFFFFFF : (Math.pow(2, wordSize * 8) - 1);

  const commit = () => {
    const newVal = parseInt(input.value, 16);
    if (!isNaN(newVal) && newVal >= 0 && newVal <= maxVal) {
      const bytes = [];
      if (memMsbFirst) {
        for (let i = wordSize - 1; i >= 0; i--) bytes.push((newVal >>> (8 * i)) & 0xFF);
      } else {
        for (let i = 0; i < wordSize; i++) bytes.push((newVal >>> (8 * i)) & 0xFF);
      }
      sendAction({ action: "write_memory", addr: absoluteAddr, data: bytes });
    }
    el.textContent = !isNaN(newVal) ? fmtWord(newVal >>> 0, memFormat) : oldVal;
    setTimeout(refreshMemory, 100);
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") commit();
    if (e.key === "Escape") { el.textContent = oldVal; }
  });
  input.addEventListener("blur", commit);
}

function editRegister(valEl, index) {
  const oldVal = valEl.textContent;
  const input = document.createElement("input");
  input.style.cssText = "width:88px;font-size:13px;text-align:right;background:var(--panel-inset);color:var(--text);border:1px solid var(--accent);padding:0 2px;font-family:inherit;";
  input.value = oldVal.slice(2);  // strip leading "0x"
  input.maxLength = 8;
  valEl.textContent = "";
  valEl.appendChild(input);
  input.focus();
  input.select();

  let committed = false;
  const commit = () => {
    if (committed) return;
    committed = true;
    const newVal = parseInt(input.value, 16);
    if (!isNaN(newVal) && newVal >= 0 && newVal <= 0xFFFFFFFF) {
      sendAction({ action: "set_register", core: currentCore, index, value: newVal });
      valEl.textContent = "0x" + newVal.toString(16).padStart(8, "0").toUpperCase();
    } else {
      valEl.textContent = oldVal;
    }
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") commit();
    if (e.key === "Escape") { committed = true; valEl.textContent = oldVal; }
  });
  input.addEventListener("blur", commit);
}

// ---- Constant table (AM243x ICSSG, Table 6-408) --------------------------
//   addr: fixed address; pru0/rtu0: core-dependent (null = not programmable/reserved)

const CTABLE = [
  { c:  0, name: "INTC",          addr: 0x00020000 },
  { c:  1, name: "IEP1",          addr: 0x0002F000 },
  { c:  2, name: "IEP1+100h",     addr: 0x0002F100 },
  { c:  3, name: "ECAP0",         addr: 0x00030000 },
  { c:  4, name: "CFG",           addr: 0x00026000 },
  { c:  5, name: "CFG+100h",      addr: 0x00026100 },
  { c:  6, name: "INTC+200h",     addr: 0x00020200 },
  { c:  7, name: "UART0",         addr: 0x00028000 },
  { c:  8, name: "IEP0+100h",     addr: 0x0002E100 },
  { c:  9, name: "ICSSG CFG",     addr: 0x00033000 },
  { c: 10, name: "TM_CFG",        pru0: 0x0002A000, rtu0: 0x0002A000 },
  { c: 11, name: "PRU Ctrl",      pru0: 0x00022000, rtu0: 0x00023800 },
  { c: 12, name: "PA_STATS_QRAM", addr: 0x00027000 },
  { c: 13, name: "PA_STATS_CRAM", addr: 0x0002C000 },
  { c: 14, name: "Reserved",      addr: 0x00024800 },
  { c: 15, name: "Reserved",      addr: 0x60000000 },
  { c: 16, name: "Reserved",      addr: 0x70000000 },
  { c: 17, name: "Reserved",      addr: 0x80000000 },
  { c: 18, name: "Reserved",      addr: 0x90000000 },
  { c: 19, name: "Reserved",      addr: 0xA0000000 },
  { c: 20, name: "Reserved",      addr: 0xB0000000 },
  { c: 21, name: "MDIO",          addr: 0x00032400 },
  { c: 22, name: "RAT SLICE",     pru0: 0x00008000, rtu0: 0x0000A000 },
  { c: 23, name: "Reserved",      addr: 0xC0000000 },
  { c: 24, name: "Data RAM0",     addr: 0x00000000 },
  { c: 25, name: "Data RAM1",     addr: 0x00002000 },
  { c: 26, name: "IEP0",          addr: 0x0002E000 },
  { c: 27, name: "MII_RT",        addr: 0x00032000 },
  { c: 28, name: "Shared RAM",    addr: 0x00010000 },
  { c: 29, name: "Reserved",      addr: 0x00000000 },
  { c: 30, name: "Reserved",      addr: 0x00000000 },
  { c: 31, name: "Reserved",      addr: 0x00000000 },
];

// Live values for the current core, from the simulator: C10/C11/C22 are
// per-core and C24-C31 follow CTBIR0/1 and CTPPR0/1, so a static table would
// be wrong. Falls back to the static values when the request fails.
let ctableLive = null;
let ctableFetchedAt = 0;

function ctableAddrForCore(entry, core) {
  if (ctableLive && ctableLive[entry.c] !== undefined) return ctableLive[entry.c];
  if (entry.addr !== undefined) return entry.addr;
  return entry[core] ?? entry.pru0 ?? 0;
}

async function refreshCtableLive() {
  ctableFetchedAt = Date.now();
  try {
    const res = await fetch(`/constant_table/${encodeURIComponent(currentCore)}`);
    if (!res.ok) throw new Error(res.statusText);
    const rows = await res.json();
    ctableLive = {};
    for (const row of rows) ctableLive[row.c] = row.addr;
  } catch (e) {
    ctableLive = null;
  }
  if (document.getElementById("ctable-tbody").hasChildNodes()) renderCtable();
}

function renderCtable() {
  const tbody = document.getElementById("ctable-tbody");
  tbody.innerHTML = "";
  for (const entry of CTABLE) {
    const isCoreDep = entry.addr === undefined;
    const addr = ctableAddrForCore(entry, currentCore);
    const addrHex = "0x" + addr.toString(16).padStart(8, "0").toUpperCase();
    const tr = document.createElement("tr");
    if (isCoreDep) tr.classList.add("ct-dep");
    tr.innerHTML =
      `<td class="ct-idx">C${entry.c}</td>` +
      `<td class="ct-name">${entry.name}</td>` +
      `<td class="ct-addr" title="Jump memory view to ${addrHex}">${addrHex}</td>`;
    tr.querySelector(".ct-addr").addEventListener("click", () => {
      memAddrInput.value = addrHex;
      refreshMemory();
    });
    tbody.appendChild(tr);
  }
}

function buildCtable() {
  renderCtable();
  refreshCtableLive();
}

function updateCtableForCore() {
  if (document.getElementById("ctable-tbody").hasChildNodes()) refreshCtableLive();
}

// Firmware can write CTBIR/CTPPR at any time, so refresh while the table is open.
function maybeRefreshCtable() {
  if (ctableSection.classList.contains("open") && Date.now() - ctableFetchedAt > 500) {
    refreshCtableLive();
  }
}

const btnCtableToggle = document.getElementById("ctable-toggle");
const ctableSection   = document.getElementById("ctable-section");
const ctableDivider   = document.getElementById("ctable-divider");

btnCtableToggle.addEventListener("click", () => {
  const open = ctableSection.classList.toggle("open");
  setButtonLabel(btnCtableToggle, open ? "C-Table ▲" : "C-Table");
  ctableDivider.style.display = open ? "" : "none";
  if (open && !document.getElementById("ctable-tbody").hasChildNodes()) {
    buildCtable();
  }
});

// ---- C-table divider drag-to-resize -----------------------------------------
(function () {
  const regBody = document.getElementById("reg-body");
  let startY, startRegH, startCtH;

  ctableDivider.addEventListener("mousedown", (e) => {
    if (!ctableSection.classList.contains("open")) return;
    e.preventDefault();
    startY = e.clientY;
    startRegH = regBody.offsetHeight;
    startCtH = ctableSection.offsetHeight;
    ctableDivider.classList.add("dragging");
    document.body.style.cursor = "row-resize";
    document.body.style.userSelect = "none";
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  });

  function onMove(e) {
    const delta = e.clientY - startY;
    const newRegH = Math.max(40, startRegH + delta);
    const newCtH  = Math.max(40, startCtH - delta);
    regBody.style.flex = `0 0 ${newRegH}px`;
    ctableSection.style.flex = `0 0 ${newCtH}px`;
  }

  function onUp() {
    ctableDivider.classList.remove("dragging");
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    document.removeEventListener("mousemove", onMove);
    document.removeEventListener("mouseup", onUp);
  }
}());

// ---- ASM syntax highlighting ---------------------------------------------

const _OPCODES = new Set([
  'LDI','MOV','ADD','ADC','SUB','SUC','RSB','RSC',
  'AND','OR','XOR','NOT','LSL','LSR',
  'SET','CLR','LMBD','MIN','MAX',
  'JMP','JAL','QBA',
  'QBEQ','QBNE','QBGT','QBGE','QBLT','QBLE','QBBS','QBBC',
  'LOOP','LBBO','SBBO','LBCO','SBCO','XIN','XOUT','XCHG',
  'HALT','SLP','NOP','WBS','WBC','ZERO','FILL','LDI32','TSEN',
  'MVIB','MVIW','MVID',
]);

function _tokenize(text) {
  let out = '';
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    // Comment
    if (ch === ';') {
      out += `<span class="hl-cmt">${escapeHtml(text.slice(i))}</span>`;
      break;
    }
    // &register prefix
    if (ch === '&') {
      const m = text.slice(i + 1).match(/^r\d{1,2}(?:\.[bw]\d)?/i);
      if (m) {
        out += `<span class="hl-reg">&amp;${escapeHtml(m[0])}</span>`;
        i += 1 + m[0].length;
        continue;
      }
    }
    // Hex number
    if (ch === '0' && /^0[xX]/.test(text.slice(i))) {
      const m = text.slice(i).match(/^0[xX][0-9a-fA-F]+/);
      out += `<span class="hl-num">${m[0]}</span>`;
      i += m[0].length;
      continue;
    }
    // Negative number
    if (ch === '-') {
      const m = text.slice(i).match(/^-\d+/);
      if (m) { out += `<span class="hl-num">${m[0]}</span>`; i += m[0].length; continue; }
    }
    // Decimal number
    if (ch >= '0' && ch <= '9') {
      const m = text.slice(i).match(/^\d+/);
      out += `<span class="hl-num">${m[0]}</span>`;
      i += m[0].length;
      continue;
    }
    // Identifier: opcode, register, or symbol reference
    if (/[A-Za-z_]/.test(ch)) {
      const m = text.slice(i).match(/^[A-Za-z_]\w*(?:\.[bw]\d)?/i);
      if (m) {
        const word = m[0];
        const up = word.toUpperCase();
        if (_OPCODES.has(up)) {
          out += `<span class="hl-op">${escapeHtml(word)}</span>`;
        } else if (/^r\d{1,2}(?:\.[bw]\d)?$/i.test(word)) {
          out += `<span class="hl-reg">${escapeHtml(word)}</span>`;
        } else {
          out += `<span class="hl-sym">${escapeHtml(word)}</span>`;
        }
        i += word.length;
        continue;
      }
    }
    out += escapeHtml(ch);
    i++;
  }
  return out;
}

function highlightAsm(rawText) {
  const text = rawText.trim();
  if (!text) return '';
  // Parser strips label prefixes from source_text, but handle them defensively
  const labelM = text.match(/^([A-Za-z_]\w*):(.*)/);
  if (labelM) {
    const lbl = `<span class="hl-lbl">${escapeHtml(labelM[1])}:</span>`;
    const rest = labelM[2].trim();
    return rest ? lbl + ' ' + _tokenize(rest) : lbl;
  }
  // Align operands: pad opcode to column 8 (all PRU opcodes are ≤ 4 chars)
  const spaceIdx = text.search(/\s/);
  if (spaceIdx === -1) {
    // opcode-only instruction (HALT, NOP, …)
    return '    ' + _tokenize(text);
  }
  const opcode   = text.slice(0, spaceIdx);
  const operands = text.slice(spaceIdx).trimStart();
  const pad      = ' '.repeat(Math.max(1, 8 - opcode.length));
  return '    ' + _tokenize(opcode) + pad + _tokenize(operands);
}

// ---- Error display --------------------------------------------------------

const errorBand = document.getElementById("error-band");

function showErrors(errors) {
  if (!errors || errors.length === 0) { clearErrors(); return; }
  errorBand.textContent = errors.join("\n");
  errorBand.style.display = "block";
}

function clearErrors() {
  errorBand.style.display = "none";
  errorBand.textContent = "";
}

// ---- Utility --------------------------------------------------------------

function escapeHtml(str) {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function flashStatus(text, cssClass) {
  if (_flashTimer !== null) {
    clearTimeout(_flashTimer);
    _flashTimer = null;
  }
  statusBadge.textContent = text;
  statusBadge.className   = cssClass;
  _flashTimer = setTimeout(() => {
    _flashTimer = null;
    updateCoresControl();
  }, 2000);
}

document.getElementById("btn-reset-layout").addEventListener("click", resetLayout);

// ---- Available cores and device target ---------------------------------------
const deviceCoreSelect = document.getElementById('device-core-select');
const deviceCoreSelectWrap = document.getElementById('device-core-select-wrap');

function showAvailableCores(cores) {
  cores = PruCores.ORDER.filter(core => cores.includes(core));
  if (JSON.stringify(availableCores) === JSON.stringify(cores)) return;
  availableCores = PruCores.ORDER.filter(core => cores.includes(core));
  renderIoBlocks();
  applyCoreSelection(PruCores.normalize(coreSelection, availableCores), true);
}

function syncDeviceCoreSelect() {
  if (!deviceCoreSelect) return;
  deviceCoreSelect.replaceChildren();
  for (const core of availableCores) {
    const option = document.createElement('option'); option.value = core; option.textContent = core.toUpperCase();
    deviceCoreSelect.appendChild(option);
  }
  if (!availableCores.includes(devicePanelCore)) devicePanelCore = currentCore;
  deviceCoreSelect.value = devicePanelCore;
  deviceCoreSelectWrap.hidden = availableCores.length < 2;
}

deviceCoreSelect?.addEventListener('change', () => {
  devicePanelCore = deviceCoreSelect.value;
  sendAction({ action: 'get_state', core: devicePanelCore });
});

// ---- Examples (one-click scenarios) ------------------------------------------
const scenarioButtons = document.querySelectorAll("[data-scenario]");
let scenarioGeneration = 0;

function updateSsiDemo(demo) {
  const result = document.getElementById('ssi-demo-result');
  if (!result) return;
  result.hidden = !demo;
  const button = document.getElementById('ssi-demo-set-position');
  button.disabled = !demo;
  if (!demo) return;
  button.dataset.core = demo.reader_core;
  document.getElementById('ssi-demo-wiring').textContent = demo.encoder_core
    ? `${demo.reader_core.toUpperCase()} reader → ${demo.encoder_core.toUpperCase()} encoder firmware: ${demo.frame_bits}-bit frame, clock pin 0, data pin 16.`
    : `${demo.reader_core.toUpperCase()} reader → encoder model: ${demo.frame_bits}-bit frame, clock GPO0, data GPI16.`;
  const value = document.getElementById('ssi-demo-position');
  syncSsiSetter(value, demo.requested_position, Math.min(demo.position_max, Number.MAX_SAFE_INTEGER));
  document.getElementById('ssi-demo-requested').textContent = String(demo.requested_position);
  document.getElementById('ssi-received-position').textContent = demo.position == null
    ? '—' : `${demo.position} (${demo.raw_frame})`;
  document.getElementById('ssi-received-error').textContent = demo.error_bits === 0
    ? 'Not present' : String(demo.error ?? '—');
  document.getElementById('ssi-received-count').textContent = String(demo.frame_count ?? '—');
  document.getElementById('ssi-firmware-status').textContent = `Reader ${demo.reader_status}` +
    (demo.encoder_core ? ` / encoder ${demo.emulator_status}` : '');
  const status = demo.reader_status || demo.emulator_status
    ? `Firmware status ${demo.reader_status || demo.emulator_status}; reload the example.`
    : demo.encoder_core && !demo.timer_enabled ? 'IEP disabled; reload the encoder example.'
    : !demo.coherent ? 'Publishing a frame…'
    : demo.frame_count ? 'Received frames. Position changes apply to the next frame.'
    : 'Ready. Press Run to receive frames.';
  const statusElement = document.getElementById('ssi-demo-status');
  if (statusElement.textContent !== status) statusElement.textContent = status;
}

document.getElementById('ssi-demo-position')?.addEventListener('input', event => {
  event.target.dataset.dirty = 'true';
  event.target.setCustomValidity('');
});
document.getElementById('ssi-demo-set-position')?.addEventListener('click', event => {
  const input = document.getElementById('ssi-demo-position');
  const position = input.valueAsNumber;
  input.setCustomValidity(Number.isSafeInteger(position) && position >= 0 && position <= Number(input.max)
    ? '' : `Enter a whole position from 0 to ${input.max}.`);
  if (!input.reportValidity()) return;
  input.dataset.pending = String(position);
  clearDeviceError();
  sendAction({ action: 'ssi_demo_position', core: event.currentTarget.dataset.core, position });
});
document.getElementById('ssi-demo-waveforms')?.addEventListener('click', () => {
  document.querySelector('[data-workspace-view="simulator"]')?.click();
});

function populateScenarios(scenarios) {
  for (const button of scenarioButtons) {
    const scenario = scenarios.find(item => item.name === button.dataset.scenario);
    button.disabled = !scenario;
    button.title = scenario ? scenario.description : "Example not offered by the server (restart it?)";
  }
}

for (const button of scenarioButtons) {
  button.addEventListener("click", () => {
    const config = readSsiFrameConfig();
    if (!config) return;
    stopRun(); stopSim();
    clearDeviceError();
    sendAction({ action: "scenario_load", name: button.dataset.scenario, config });
  });
}

// The server has already reset and set up the simulator; bring every view in line.
async function applyScenario(scenario) {
  const generation = ++scenarioGeneration;
  applyCoreSelection(PruCores.normalize({used:scenario.cores, shown:scenario.cores,
    focus:scenario.lead}, availableCores), true);
  devicePanelCore = scenario.lead;
  syncDeviceCoreSelect();
  for (const core of scenario.cores) sendAction({ action: "get_state", core });
  const ui = scenario.ui || {};
  captureStride = ui.capture_stride || null;
  document.getElementById("graph-clear-btn").click();   // no samples from the previous example
  if (ui.capture_stride) {
    document.getElementById("graph-win-sel").value = String(ui.graph_window);
    graphResizeWindow(ui.graph_window);
    graphSetRecording(true);
    drawGraph();
  }
  if (ui.memory_addr !== undefined) {
    memAddrInput.value = "0x" + ui.memory_addr.toString(16).padStart(8, "0").toUpperCase();
    memLenInput.value = String(ui.memory_length);
    memAutoRefreshBox.checked = true;
    memAutoRefresh = true;
    refreshMemory();
  }
  document.querySelector(`[data-workspace-view="${ui.view || "simulator"}"]`)?.click();
  if (ui.view === 'io') document.querySelector('[data-io-tab="devices"]')?.click();
  selectEditorCore(scenario.lead);
  // Keep each core's firmware in its own editor workspace.
  for (const core of [...scenario.cores].reverse()) {
    const path = scenario.firmware[core];
    try {
      const res = await fetch(`/source/${path}`);
      if (res.ok) {
        const source = await res.text();
        if (generation !== scenarioGeneration) return;
        openFileAsTab(path, source, core);
      }
    } catch (_) { /* the disassembly panels still show the loaded program */ }
  }
}

function buildMCRegTable(core) {
  const tbody = document.getElementById(`mc-${core}-reg-tbody`);
  tbody.innerHTML = "";
  for (let i = 0; i < 32; i++) {
    const tr = document.createElement("tr");
    tr.id = `mc-${core}-reg-row-${i}`;
    const html = `<td class="reg-name">R${i}</td><td class="reg-val" id="mc-${core}-reg-val-${i}">0x00000000</td>`;
    tr.innerHTML = html;
    const valCell = tr.querySelector(".reg-val");
    const regIdx = i;
    valCell.addEventListener("dblclick", () => editMCRegister(valCell, core, regIdx));
    tbody.appendChild(tr);
  }
}

function editMCRegister(valEl, core, index) {
  const oldVal = valEl.textContent;
  const input = document.createElement("input");
  input.style.cssText = "width:88px;font-size:13px;text-align:right;background:var(--panel-inset);color:var(--text);border:1px solid var(--accent);padding:0 2px;font-family:inherit;";
  input.value = oldVal.slice(2);
  input.maxLength = 8;
  valEl.textContent = "";
  valEl.appendChild(input);
  input.focus();
  input.select();

  let committed = false;
  const commit = () => {
    if (committed) return;
    committed = true;
    const newVal = parseInt(input.value, 16);
    if (!isNaN(newVal) && newVal >= 0 && newVal <= 0xFFFFFFFF) {
      sendAction({ action: "set_register", core, index, value: newVal });
      valEl.textContent = "0x" + newVal.toString(16).padStart(8, "0").toUpperCase();
    } else {
      valEl.textContent = oldVal;
    }
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") commit();
    if (e.key === "Escape") { committed = true; valEl.textContent = oldVal; }
  });
  input.addEventListener("blur", commit);
}

function updateMCUI(state) {
  if (state.core !== "pru0" && state.core !== mcPartner) return;   // core not shown
  // The second MC panel's DOM ids are the "rtu0" slot; the partner core
  // (RTU0 or PRU1) renders into it.
  const core = state.core === "pru0" ? "pru0" : "rtu0";

  // PC badge in panel title
  const pcBadge = document.getElementById(`mc-${core}-pc`);
  if (pcBadge) pcBadge.textContent = `PC: ${state.pc}`;

  // Carry
  const carryEl = document.getElementById(`mc-${core}-carry`);
  if (carryEl) carryEl.textContent = state.carry ? "1" : "0";

  // MAC indicator
  if (state.mac) {
    const modeEl = document.getElementById(`mc-${core}-mac-mode`);
    if (modeEl) modeEl.textContent = state.mac.mode ? "ACC" : "MPY";
    const macCarryEl = document.getElementById(`mc-${core}-mac-carry`);
    if (macCarryEl) macCarryEl.textContent = state.mac.acc_carry ? " CARRY" : "";
  }

  // CRC indicator
  if (state.crc) {
    const crcModeEl = document.getElementById(`mc-${core}-crc-mode`);
    if (crcModeEl) crcModeEl.textContent = state.crc.mode;
    const crcValueEl = document.getElementById(`mc-${core}-crc-value`);
    if (crcValueEl) crcValueEl.textContent = state.crc.value;
  }

  // Registers
  updateMCRegisters(core, state.registers);

  // Source listing
  updateMCSource(core, state.instructions, state.pc, state.labels || {});

  // Breakpoints
  if (state.breakpoints) mcBreakpoints[core] = new Set(state.breakpoints);

  // Per-core halted/break state → update status badge
  mcHaltedState[core] = !!state.halted;
  mcBreakState[core]  = !!state.at_breakpoint;
  updateMCStatus();

  // Per-core counters and IO
  if (core === "pru0") {
    cntCycles.textContent = state.cycles;
    cntStalls.textContent = state.stall_cycles;
    cntInstrs.textContent = state.instruction_count;
    cntIpc.textContent    = state.ipc.toFixed(3);
    cntPc.textContent     = state.pc;
    updateSDPanel(state.io);
    updateI2CPanel(state.io);
    // Update SPAD columns in PRU0 MC reg panel
    syncSpadBanks(state.spad);
    if (mcSpadVisible.size > 0) updateMCSpad(state.spad);
  } else if (core === "rtu0") {
    document.getElementById("cnt-rtu-cycles").textContent = state.cycles;
    document.getElementById("cnt-rtu-stalls").textContent = state.stall_cycles;
    document.getElementById("cnt-rtu-pc").textContent     = state.pc;
  }

  memAutoOnStateChange();
}

function updateMCSpad(spad) {
  if (!spad) return;
  for (const bank of SPAD_BANKS) {
    if (!mcSpadVisible.has(bank.key)) continue;
    const words = spad[bank.key];
    if (!words) continue;
    const prev = mcPrevSpad[bank.key] || new Array(bank.count).fill("0x00000000");
    for (let j = 0; j < bank.count; j++) {
      const regIdx = j + bank.regStart;
      const cell = document.getElementById(`mc-spad-${bank.key}-${regIdx}`);
      if (!cell) continue;
      const newVal = words[j];
      cell.textContent = newVal;
      cell.classList.toggle("changed", newVal !== prev[j]);
    }
    mcPrevSpad[bank.key] = [...words];
  }
}

function updateMCStatus() {
  const anyBreak  = mcBreakState.pru0  || mcBreakState.rtu0;
  const anyHalted = mcHaltedState.pru0 || mcHaltedState.rtu0;
  if (anyBreak) {
    statusBadge.textContent = "BREAK";
    statusBadge.className   = "halted";
    stopRun(); stopSim();
  } else if (anyHalted) {
    statusBadge.textContent = "HALTED";
    statusBadge.className   = "halted";
    stopRun(); stopSim();
  } else {
    statusBadge.textContent = "RUNNING";
    statusBadge.className   = "";
  }
}

function updateMCRegisters(core, regs) {
  const prev = mcPrevRegs[core];
  for (let i = 0; i < 32; i++) {
    const valEl = document.getElementById(`mc-${core}-reg-val-${i}`);
    const rowEl = document.getElementById(`mc-${core}-reg-row-${i}`);
    if (!valEl) continue;
    if (valEl.querySelector("input")) continue;
    const newVal = regs[i];
    valEl.textContent = newVal;
    rowEl.classList.toggle("changed", newVal !== prev[i]);
  }
  mcPrevRegs[core] = [...regs];
}

function updateMCSource(core, instructions, pc, labels) {
  const listEl = document.getElementById(`mc-${core}-source-list`);
  if (!listEl) return;

  const addrToLabels = {};
  for (const [name, addr] of Object.entries(labels)) {
    if (!addrToLabels[addr]) addrToLabels[addr] = [];
    addrToLabels[addr].push(name);
  }
  for (const addr of Object.keys(addrToLabels)) addrToLabels[addr].sort();

  const newKey = instructions.map(i => i.addr + ':' + i.text).join('|')
               + '|' + Object.entries(labels).sort().join('|');

  if (newKey !== mcLastSourceKey[core]) {
    mcLastSourceKey[core] = newKey;
    listEl.innerHTML = "";

    instructions.forEach((instr) => {
      (addrToLabels[instr.addr] || []).forEach(name => {
        const lblLi = document.createElement("li");
        lblLi.className = "lbl-line";
        const dot = document.createElement("span");
        dot.className = "bp-dot";
        dot.textContent = "●";
        const src = document.createElement("span");
        src.className = "src";
        src.innerHTML = `<span class="hl-lbl">${escapeHtml(name)}:</span>`;
        lblLi.appendChild(dot);
        lblLi.appendChild(src);
        listEl.appendChild(lblLi);
      });

      const li = document.createElement("li");
      li.id = `mc-${core}-src-line-${instr.addr}`;
      li.dataset.address = String(instr.addr);
      const bpDot = document.createElement("span");
      bpDot.className = "bp-dot";
      bpDot.textContent = "●";
      const addrSpan = document.createElement("span");
      addrSpan.className = "addr";
      addrSpan.textContent = `${instr.addr}:`;
      const srcSpan = document.createElement("span");
      srcSpan.className = "src";
      srcSpan.innerHTML = highlightAsm(instr.text);
      li.appendChild(bpDot);
      li.appendChild(addrSpan);
      li.appendChild(srcSpan);
      listEl.appendChild(li);
    });
  }

  // Breakpoint markers
  listEl.querySelectorAll(`li[id^='mc-${core}-src-line-']`).forEach(li => {
    const addr = parseInt(li.id.replace(`mc-${core}-src-line-`, ""), 10);
    li.classList.toggle("has-bp", mcBreakpoints[core].has(addr));
  });

  // Current PC highlight
  listEl.querySelectorAll("li.current-pc").forEach(el => el.classList.remove("current-pc"));
  const currentLine = document.getElementById(`mc-${core}-src-line-${pc}`);
  if (currentLine) {
    currentLine.classList.add("current-pc");
    currentLine.scrollIntoView({ block: "nearest", behavior: "auto" });
  }

  // The slot's DOM ids are fixed; the core it shows is whichever is chosen.

}

// ---- CORES deck and shared inspector -----------------------------------------
function persistCoreSelection() {
  try { localStorage.setItem('pru-cores-v1', JSON.stringify(coreSelection)); } catch (_) {}
}

function initCoresControl() {
  coresDeck = createCoresDeck(document.getElementById('cores-control'), {
    action: action => {
      if (!executionReady && ['use','use-all'].includes(action.type)) return;
      const next = PruCores.transition(coreSelection, action, availableCores);
      if (action.type === 'use' && JSON.stringify(next.used) === JSON.stringify(coreSelection.used)) {
        coresDeck.shake(action.core);
      }
      if (action.type === 'use' && !coreSelection.used.includes(action.core) && next.used.includes(action.core)) {
        // Using a core reveals it: clear the per-panel hidden overrides too.
        for (const panelId of ['source', 'registers']) {
          if (typeof getCoreVisibility === 'function' && !getCoreVisibility(panelId, action.core)) setCoreVisibility(panelId, action.core, true);
        }
        applyCoreSelection(PruCores.transition(next, {type:'show', core:action.core}, availableCores));
        coresDeck.pulse(action.core);
      } else {
        applyCoreSelection(next);
      }
      if (action.type === 'solo' && next.used.includes(action.core)) selectEditorCore(action.core);
    },
    setClock: setClockDirect,
  });
  renderCorePanes(); syncDeviceCoreSelect(); updateCoresControl();
  document.addEventListener('pru-cores-reset', () => {
    const first = coreSelection.used[0];
    applyCoreSelection({...coreSelection, shown:[first], focus:first});
  });
  document.addEventListener('pru-layout-changed', () => renderCorePanes());
}

function applyCoreSelection(next, fromSession = false) {
  next = PruCores.normalize(next, availableCores);
  const usedChanged = JSON.stringify(next.used) !== JSON.stringify(coreSelection.used);
  const panesChanged = next.focus !== currentCore || JSON.stringify(next.shown) !== JSON.stringify(coreSelection.shown);
  if (usedChanged && !fromSession) {
    stopRun(); stopSim();
    sendAction({action:'set_execution_cores', cores:next.used});
  }
  const focusChanged = next.focus !== currentCore;
  coreSelection = next;
  currentCore = next.focus;
  multiCoreMode = next.used.length > 1;
  if (focusChanged) {
    // Inspection must not detach a running device or change execution membership.
    selectEditorCore(currentCore);
    prevRegisters = mcFreshRegs(); _lastSourceKey = '';
    clientBreakpoints = new Set();
    renderBpBar("", currentCore, clientBreakpoints);
    sourceList.replaceChildren(); initSpadState();
    devicePanelCore = currentCore;
    updateCtableForCore();
  }
  persistCoreSelection();
  if (panesChanged) renderCorePanes();
  syncDeviceCoreSelect();
  for (const state of Object.values(coreStates)) paintCoreState(state, true);
  updateCoresControl();
  for (const core of new Set([...next.used, devicePanelCore])) sendAction({action:'get_state',core});
}

// Show or hide one core in one panel group. Hiding the focus core moves focus to
// another core still visible in that panel, through the normal selection path.
function setPaneCoreVisible(panelId, core, visible) {
  if (typeof setCoreVisibility !== 'function') return;
  let nextFocus = null;
  if (!visible && core === currentCore) {
    nextFocus = coreSelection.shown.find(c => c !== core && getCoreVisibility(panelId, c)) || null;
  }
  setCoreVisibility(panelId, core, visible);
  if (nextFocus) applyCoreSelection(PruCores.transition(coreSelection, {type:'focus', core:nextFocus}, availableCores));
}

function paneHeading(pane, core, kind) {
  let heading = pane.querySelector('.core-pane-heading');
  if (!heading) { heading = document.createElement('div'); heading.className = 'core-pane-heading'; pane.prepend(heading); }
  if (heading.dataset.core !== core) {
    heading.dataset.core = core;
    heading.replaceChildren();
    const name = document.createElement('b'); name.textContent = core.toUpperCase();
    const value = document.createElement('span'); value.dataset.paneReadout = kind;
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '×';
    const panelId = kind === 'pc' ? 'source' : 'registers';
    close.setAttribute('aria-label', `Hide ${core.toUpperCase()} in ${panelId === 'source' ? 'Source' : 'Registers'}`);
    close.addEventListener('click', () => setPaneCoreVisible(panelId, core, false));
    heading.append(name, value, close);
  }
  pane.dataset.core = core;
  pane.style.setProperty('--core-color', `var(--core-${core})`);
}

function renderCorePanes() {
  const sources = document.getElementById('source-panes');
  const registers = document.getElementById('reg-body');
  const sourceFocus = sourceFocusPane;
  const registerFocus = registerFocusPane;

  // Determine visibility per panel per core (default true when no entry)
  const srcVis  = core => typeof getCoreVisibility === 'function' ? getCoreVisibility('source', core) : true;
  const regVis  = core => typeof getCoreVisibility === 'function' ? getCoreVisibility('registers', core) : true;

  // Effective shown lists after applying per-core visibility.
  // All cores (including focus core) are subject to the user's toggle.
  const shownSrc = coreSelection.shown.filter(c => srcVis(c));
  const shownReg = coreSelection.shown.filter(c => regVis(c));

  sources.dataset.count   = String(shownSrc.length);
  registers.dataset.count = String(shownReg.length);
  // More than one core in use keeps every pane labelled, even when only one is visible.
  const multi = coreSelection.shown.length > 1 ? '1' : '0';
  sources.dataset.multi = multi; registers.dataset.multi = multi;

  for (const extra of sources.querySelectorAll('.core-extra-pane')) {
    if (!coreSelection.shown.includes(extra.dataset.core) || extra.dataset.core === currentCore || !srcVis(extra.dataset.core)) extra.remove();
  }
  for (const extra of registers.querySelectorAll('.core-extra-pane')) {
    if (!coreSelection.shown.includes(extra.dataset.core) || extra.dataset.core === currentCore || !regVis(extra.dataset.core)) extra.remove();
  }

  for (const core of coreSelection.shown) {
    if (core === currentCore) {
      if (srcVis(core)) { paneHeading(sourceFocus, core, 'pc'); sources.appendChild(sourceFocus); }
      else if (sourceFocus.parentNode === sources) sources.removeChild(sourceFocus);
      if (regVis(core)) { paneHeading(registerFocus, core, 'carry'); registers.appendChild(registerFocus); }
      else if (registerFocus.parentNode === registers) registers.removeChild(registerFocus);
      continue;
    }
    // Source pane
    if (srcVis(core)) {
      let source = document.getElementById(`core-source-${core}`);
      if (!source) {
        source = document.createElement('section'); source.className = 'core-pane core-extra-pane'; source.id = `core-source-${core}`;
        source.innerHTML = `<div class="core-scroll"><ul class="source-list" id="mc-${core}-source-list"></ul></div>`;
        source.addEventListener('dblclick', e => {
          const line = e.target.closest('li[data-address]');
          if (line) sendAction({action:'toggle_breakpoint',core,addr:Number(line.dataset.address)});
        });
        mcLastSourceKey[core] = '';
      }
      paneHeading(source, core, 'pc'); sources.appendChild(source);
    }
    // Register pane
    if (regVis(core)) {
      let reg = document.getElementById(`core-register-${core}`);
      if (!reg) {
        reg = document.createElement('section'); reg.className = 'core-pane core-extra-pane'; reg.id = `core-register-${core}`;
        reg.innerHTML = `<div class="core-scroll"><table class="reg-table"><tbody id="mc-${core}-reg-tbody"></tbody></table></div>`;
        paneHeading(reg, core, 'carry'); registers.appendChild(reg);
        mcPrevRegs[core] = mcFreshRegs(); buildMCRegTable(core);
      } else { paneHeading(reg, core, 'carry'); registers.appendChild(reg); }
    }
  }

  for (const id of ['source-core-chips','register-core-chips']) {
    const panelId = id === 'source-core-chips' ? 'source' : 'registers';
    const visFn   = id === 'source-core-chips' ? srcVis : regVis;
    const chips = document.getElementById(id); chips.replaceChildren();
    for (const core of coreSelection.shown) {
      const visible = visFn(core);
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = `core-chip${visible ? ' visible' : ' hidden'}`;
      chip.textContent = core.toUpperCase();
      chip.style.setProperty('--core-color', `var(--core-${core})`);
      chip.title = `${visible ? 'Hide' : 'Show'} ${core.toUpperCase()} in this panel`;
      chip.setAttribute('aria-pressed', String(visible));
      chip.addEventListener('click', (e) => {
        e.stopPropagation();
        setPaneCoreVisible(panelId, core, !visible);
      });
      chips.appendChild(chip);
    }
  }

  document.getElementById('carry-row').hidden = coreSelection.shown.length > 1;
}

function paintCoreState(state, fromCache = false) {
  const core = state.core;
  if (core === currentCore) updateUI(state, fromCache);
  else {
    if (coreSelection.shown.includes(core)) {
      mcBreakpoints[core] = new Set(state.breakpoints || []);
      updateMCRegisters(core, state.registers);
      updateMCSource(core, state.instructions, state.pc, state.labels || {});
    }
    if (core === devicePanelCore) updateDevicePanel(state.io, core);
  }
  // Each I/O Pins block paints only from its own core's state, focus or not.
  updatePins(state.io, core);
  for (const pane of document.querySelectorAll('.core-pane')) {
    if (pane.dataset.core !== core) continue;
    const field = pane.querySelector('[data-pane-readout]');
    if (field) field.textContent = field.dataset.paneReadout === 'pc' ? `PC ${state.pc}`
      : `Carry ${state.carry ? 1 : 0}${state.crc ? ` · ${state.crc.mode} ${state.crc.value}` : ''}`;
  }
}

function updateCoreState(state) {
  if (!availableCores.includes(state.core)) return;
  coreStates[state.core] = state;
  updatePwmPads(state.io || {});
  paintCoreState(state, !!state.view_only);
  updateCoresControl();
}

function updateCoresControl() {
  const processorSelect = document.getElementById('processor-select');
  if (processorSelect) processorSelect.disabled = processorChanging || running || simRunning || sharedExecution.running;
  if (!coresDeck) return;
  coresDeck.update({selection:coreSelection, available:availableCores, states:coreStates,
    clocks:clockState, running:running || simRunning || sharedExecution.running, busy:!executionReady || clockChanging || runPending !== null});
  const label = currentCore.toUpperCase();
  syncEditorCoreSelect();
  const focusLabel = document.getElementById('bp-focus-core');
  focusLabel.textContent = label;
  focusLabel.style.setProperty('--core-color', `var(--core-${currentCore})`);
  const tele = document.getElementById('telemetry-cores');
  const key = coreSelection.used.join(',');
  if (tele.dataset.cores !== key) {
    tele.dataset.cores = key; tele.replaceChildren();
    for (const core of coreSelection.used) {
      const button = document.createElement('button'); button.type = 'button'; button.dataset.core = core;
      button.textContent = core.toUpperCase(); button.style.setProperty('--core-color', `var(--core-${core})`);
      button.title = `Inspect ${core.toUpperCase()} and target it in the Assembly Editor`;
      button.addEventListener('click', () => {
        applyCoreSelection(PruCores.transition(coreSelection,{type:'focus',core},availableCores));
        selectEditorCore(core);
      });
      tele.appendChild(button);
    }
  }
  for (const button of tele.children) button.setAttribute('aria-pressed',String(button.dataset.core === currentCore));
  const anyBreak = coreSelection.used.some(core => coreStates[core]?.at_breakpoint);
  const active = running || simRunning || sharedExecution.running;
  statusBadge.textContent = anyBreak ? 'BREAK' : active ? 'RUNNING' : 'HALTED';
  statusBadge.className = active ? 'running' : 'halted';
  setButtonLabel(btnRun, active ? 'Stop' : 'Run');
  btnRun.classList.toggle('btn-reset', active);
  btnRun.classList.toggle('btn-run', !active);
  const activeSim = simRunning || (sharedExecution.running && sharedExecution.mode === 'sim');
  setButtonLabel(btnSim, activeSim ? 'Stop SIM' : 'SIM');
  btnSim.classList.toggle('btn-reset', activeSim);
  btnSim.classList.toggle('btn-sim', !activeSim);
}

function requestSelectedStep() {
  if (clockChanging || runPending !== null || !ws || ws.readyState !== WebSocket.OPEN || executionStartPending !== null) return;
  if (sharedExecution.running && !sharedExecution.owner && !simRunning) sendAction({action:'stop_execution'});
  const cores = executionCores();
  if (cores.length > 1) {
    const run_id = ++runSequence; runPending = run_id;
    sendAction({action:'step_multicore',core:cores[0],partners:cores.slice(1),run_id,managed:simRunning});
  } else sendAction({action:'step',core:cores[0],count:1,managed:simRunning});
}

// ---- Init -----------------------------------------------------------------

wireBpBar("", () => currentCore);

initUI();
connect();

// Breakpoint toggle via double-click on any source line (event delegation)
sourceList.addEventListener("dblclick", (e) => {
  const li = e.target.closest("li[id^='src-line-']");
  if (!li) return;
  const addr = parseInt(li.id.replace("src-line-", ""), 10);
  if (!isNaN(addr)) sendAction({ action: "toggle_breakpoint", core: currentCore, addr });
});

// Keyboard shortcuts (Space, ArrowRight, ArrowLeft, ?) — skip when typing in inputs
document.addEventListener("keydown", (e) => {
  if (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(e.target.tagName) || e.target.isContentEditable) return;
  if (e.key === "?") {
    helpModal.style.display !== "none" ? closeHelp() : openHelp();
    return;
  }
  if (e.key === " ") {
    e.preventDefault();
    const pcLine = sourceList.querySelector('li.current-pc');
    if (!pcLine) return;
    const addr = parseInt(pcLine.id.replace('src-line-', ''), 10);
    if (!isNaN(addr)) sendAction({action:'toggle_breakpoint', core:currentCore, addr});
  } else if (e.key === "ArrowRight") {
    e.preventDefault();
    stopRun(); stopSim();
    requestSelectedStep();
  } else if (e.key === "ArrowLeft") {
    e.preventDefault();
    stopRun(); stopSim();
    if (multiCoreMode) {
      sendAction({ action: "step_back", core: executionCores()[0] });
    } else {
      sendAction({ action: "step_back", core: currentCore });
    }
  }
});

// ---- UART decoder controls -------------------------------------------------

document.getElementById("uart-record-btn").addEventListener("click", () => {
  graphSetRecording(!signalGraph.recording);
});

document.getElementById("uart-decode-btn").addEventListener("click", () => {
  const samples  = graphGetSamples();
  const statusEl = document.getElementById("uart-status");
  const outputEl = document.getElementById("uart-output");
  const hintEl   = document.getElementById("uart-hint");

  const showHint = (msg) => {
    hintEl.textContent = msg;
    hintEl.style.display = "";
    statusEl.style.display = "none";
    outputEl.style.display = "none";
  };

  if (samples.length === 0) {
    return showHint("Click Record, then run the firmware to capture GPO0. Stop recording, then click Decode.");
  }

  const { bytes, tBit, error } = decodeUART(samples);

  if (error === "empty" || error === "noisy") {
    return showHint("Signal too noisy to auto-detect bit width");
  }
  if (error === "idle") {
    return showHint("No UART activity detected on GPO0");
  }

  hintEl.style.display = "none";
  statusEl.textContent = `Auto-detected: ${tBit} steps/bit · ${bytes.length} bytes decoded`;
  statusEl.style.display = "";
  outputEl.innerHTML = renderUARTBytes(bytes);
  outputEl.style.display = "";
});

document.getElementById("uart-clear-btn").addEventListener("click", () => {
  document.getElementById("uart-status").style.display = "none";
  document.getElementById("uart-output").style.display = "none";
  document.getElementById("uart-hint").textContent = "Click Record, then run the firmware to capture GPO0. Stop recording, then click Decode.";
  document.getElementById("uart-hint").style.display = "";
});

/* ───────────── UART RX Inject ───────────── */

(function() {
  const modeHex   = document.getElementById("uart-inj-mode-hex");
  const modeAscii = document.getElementById("uart-inj-mode-ascii");
  const payloadEl = document.getElementById("uart-inj-payload");
  const countEl   = document.getElementById("uart-inj-byte-count");
  if (!modeHex || !modeAscii || !payloadEl || !countEl) {
    console.warn("UART Inject: missing DOM elements, skipping init");
    return;
  }
  let currentMode = "hex";

  function parseHexInput(str) {
    const tokens = str.trim().split(/\s+/).filter(t => t.length > 0);
    const bytes = [];
    for (const t of tokens) {
      if (!/^[0-9a-fA-F]{1,2}$/.test(t)) return null;
      bytes.push(parseInt(t, 16));
    }
    return bytes.length > 0 ? bytes : null;
  }

  function parseAsciiInput(str) {
    if (str.length === 0) return null;
    const bytes = [];
    for (let i = 0; i < str.length; i++) {
      bytes.push(str.charCodeAt(i) & 0xFF);
    }
    return bytes;
  }

  function bytesToHex(bytes) {
    return bytes.map(b => b.toString(16).padStart(2, "0").toUpperCase()).join(" ");
  }

  function bytesToAscii(bytes) {
    return bytes.map(b => (b >= 32 && b < 127) ? String.fromCharCode(b) : "\u00B7").join("");
  }

  function updateByteCount() {
    if (currentMode === "ascii") {
      const len = payloadEl.value.length;
      countEl.textContent = "(" + len + " byte" + (len !== 1 ? "s" : "") + ")";
      countEl.style.display = "";
    } else {
      countEl.style.display = "none";
    }
  }

  function switchMode(mode) {
    if (mode === currentMode) return;
    let bytes;
    if (currentMode === "hex") {
      bytes = parseHexInput(payloadEl.value);
    } else {
      bytes = parseAsciiInput(payloadEl.value);
    }
    currentMode = mode;
    modeHex.classList.toggle("active", mode === "hex");
    modeAscii.classList.toggle("active", mode === "ascii");
    if (bytes) {
      payloadEl.value = (mode === "hex") ? bytesToHex(bytes) : bytesToAscii(bytes);
    }
    updateByteCount();
  }

  modeHex.addEventListener("click", () => switchMode("hex"));
  modeAscii.addEventListener("click", () => switchMode("ascii"));
  payloadEl.addEventListener("input", updateByteCount);

  // Expose for inject handler
  window._uartInjectGetBytes = function() {
    if (currentMode === "hex") {
      return parseHexInput(payloadEl.value);
    } else {
      return parseAsciiInput(payloadEl.value);
    }
  };

  document.getElementById("uart-inj-reset-btn").addEventListener("click", () => {
    switchMode("hex");
    payloadEl.value = payloadEl.defaultValue;
    document.getElementById("uart-inj-pin").value = "0";
    for (const id of ["uart-inj-baud", "uart-inj-frames"]) {
      const input = document.getElementById(id);
      input.value = input.defaultValue;
    }
    updateByteCount();
    const statusEl = document.getElementById("uart-inj-status");
    statusEl.textContent = "";
    statusEl.style.display = "none";
  });

  // Inject button handler
  const injBtn = document.getElementById("uart-inj-btn");
  if (!injBtn) { console.warn("UART Inject: btn not found"); return; }
  injBtn.addEventListener("click", () => {
    const statusEl = document.getElementById("uart-inj-status");
    const bytes = window._uartInjectGetBytes();

    if (!bytes || bytes.length === 0) {
      statusEl.textContent = "\u2717 Invalid payload \u2014 enter space-separated hex bytes or ASCII text";
      statusEl.style.color = "var(--halted)";
      statusEl.style.display = "";
      return;
    }

    const baudStr = document.getElementById("uart-inj-baud").value.trim();
    const baudMb = parseFloat(baudStr);
    if (isNaN(baudMb) || baudMb <= 0 || baudMb > 10) {
      statusEl.textContent = "\u2717 Baud must be between 0.01 and 10.00 Mb";
      statusEl.style.color = "var(--halted)";
      statusEl.style.display = "";
      return;
    }
    const baudrate = Math.round(baudMb * 1_000_000);

    const framesVal = parseInt(document.getElementById("uart-inj-frames").value, 10);
    if (isNaN(framesVal) || framesVal < 1 || framesVal > 100) {
      statusEl.textContent = "\u2717 Frames must be between 1 and 100";
      statusEl.style.color = "var(--halted)";
      statusEl.style.display = "";
      return;
    }

    const pin = parseInt(document.getElementById("uart-inj-pin").value, 10);

    sendAction({
      action: "uart_inject",
      core: currentCore,
      pin: pin,
      payload: bytes,
      baudrate: baudrate,
      frames: framesVal,
    });

    statusEl.textContent = "\u231B Arming...";
    statusEl.style.color = "var(--text-dim)";
    statusEl.style.display = "";
  });
})();

// ---- GP Mux mode selector (GPCFG.PRU_GP_MUX_SEL) ---------------------------
// The selectors live in the I/O Pins blocks (see buildIoBlock). These links sit
// in the Peripherals tab, which follows the focus core, so they write to it.
(function () {
  for (const [id, mux] of [["sd-switch-gpio", 0], ["sd-switch-sd", 3], ["pi-switch-pi", 1]]) {
    document.getElementById(id)?.addEventListener("click", (e) => {
      e.preventDefault();
      sendAction({ action: "gpcfg_write", core: currentCore, mux_sel: mux });
    });
  }
})();

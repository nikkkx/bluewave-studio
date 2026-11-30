const EQ_FREQS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
const EQ_LABELS = ["31", "62", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"];

const appState = {
  system: {},
  capabilities: {},
  devices: [],
  selectedDeviceId: null,
  selectedProfileId: "generic",
  presets: {},
  userConfig: { custom_presets: {}, ble_mappings: {}, last_eq: {} },
  eq: {
    enabled: false,
    preset: "boat_signature",
    preamp: 0,
    bass: 0,
    treble: 0,
    bands: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
  },
  activeAcousticMode: "normal",
  activePerfMode: "music",
  bleDevice: null,
  bleServer: null,
  bleCharacteristics: new Map(), // uuid -> BluetoothRemoteGATTCharacteristic
};

// Web Audio preview graph
let audioCtx = null;
let analyser = null;
let preampGain = null;
let bassFilter = null;
let trebleFilter = null;
let bandFilters = [];
let activeSourceCleanup = null;
let animFrameId = null;

function toast(msg) {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

async function api(url, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  return res.json();
}

function initTabs() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });
}

let eqInFlight = false;
let eqPending = false;

async function scheduleLiveEqApply() {
  if (!document.getElementById("autoApplyCheck").checked) return;
  if (!appState.eq.enabled) {
    appState.eq.enabled = true;
    document.getElementById("systemEqToggle").checked = true;
  }
  if (eqInFlight) {
    eqPending = true;
    return;
  }
  eqInFlight = true;
  try {
    do {
      eqPending = false;
      await applySystemEq({ silent: true });
    } while (eqPending);
  } finally {
    eqInFlight = false;
  }
}

function buildEqSliders() {
  const container = document.getElementById("eqSlidersContainer");
  container.innerHTML = "";
  EQ_LABELS.forEach((label, idx) => {
    const band = document.createElement("div");
    band.className = "eq-band";
    band.innerHTML = `
      <span class="eq-gain" id="bandVal-${idx}">0.0</span>
      <div class="eq-slider-wrap">
        <input type="range" id="bandSlider-${idx}" min="-12" max="12" step="0.5" value="0" />
      </div>
      <span class="eq-freq">${label}</span>
    `;
    const slider = band.querySelector("input");
    slider.addEventListener("input", () => {
      appState.eq.bands[idx] = parseFloat(slider.value);
      appState.eq.preset = "custom";
      document.getElementById("eqPresetSelect").value = "custom";
      updateEqLabelsAndPreview();
      scheduleLiveEqApply();
    });
    container.appendChild(band);
  });
}

function updateEqLabelsAndPreview() {
  document.getElementById("preampVal").textContent = `${appState.eq.preamp.toFixed(1)} dB`;
  document.getElementById("bassVal").textContent = `${appState.eq.bass.toFixed(1)} dB`;
  document.getElementById("trebleVal").textContent = `${appState.eq.treble.toFixed(1)} dB`;
  document.getElementById("preampSlider").value = appState.eq.preamp;
  document.getElementById("bassSlider").value = appState.eq.bass;
  document.getElementById("trebleSlider").value = appState.eq.treble;

  appState.eq.bands.forEach((val, idx) => {
    const el = document.getElementById(`bandVal-${idx}`);
    const sl = document.getElementById(`bandSlider-${idx}`);
    if (el) el.textContent = val > 0 ? `+${val.toFixed(1)}` : val.toFixed(1);
    if (sl) sl.value = val;
  });

  drawEqCurve();
  syncWebAudioEq();
}

function drawEqCurve() {
  const canvas = document.getElementById("eqCurveCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const padX = 28;
  const padY = 14;

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#080c14";
  ctx.fillRect(0, 0, w, h);

  // Grid lines (+12, 0, -12 dB)
  ctx.strokeStyle = "rgba(255, 255, 255, 0.06)";
  ctx.lineWidth = 1;
  [0, 0.25, 0.5, 0.75, 1].forEach((t) => {
    const y = padY + t * (h - padY * 2);
    ctx.beginPath();
    ctx.moveTo(padX, y);
    ctx.lineTo(w - padX, y);
    ctx.stroke();
  });

  // 0dB center line slightly brighter
  ctx.strokeStyle = "rgba(56, 189, 248, 0.16)";
  ctx.beginPath();
  ctx.moveTo(padX, h / 2);
  ctx.lineTo(w - padX, h / 2);
  ctx.stroke();

  const pts = appState.eq.bands.map((g, idx) => {
    const x = padX + (idx / (EQ_LABELS.length - 1)) * (w - padX * 2);
    const clamped = Math.max(-12, Math.min(12, g));
    const y = h / 2 - (clamped / 12) * (h / 2 - padY);
    return { x, y };
  });

  // Smooth spline
  const grad = ctx.createLinearGradient(0, 0, w, 0);
  grad.addColorStop(0, "#38bdf8");
  grad.addColorStop(1, "#a78bfa");

  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 0; i < pts.length - 1; i++) {
    const mx = (pts[i].x + pts[i + 1].x) / 2;
    const my = (pts[i].y + pts[i + 1].y) / 2;
    ctx.quadraticCurveTo(pts[i].x, pts[i].y, mx, my);
  }
  ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);

  ctx.save();
  ctx.strokeStyle = grad;
  ctx.lineWidth = 3;
  ctx.shadowColor = "#38bdf8";
  ctx.shadowBlur = 12;
  ctx.stroke();
  ctx.restore();

  // Fill under curve
  ctx.lineTo(pts[pts.length - 1].x, h - padY);
  ctx.lineTo(pts[0].x, h - padY);
  ctx.closePath();
  const fillGrad = ctx.createLinearGradient(0, padY, 0, h - padY);
  fillGrad.addColorStop(0, "rgba(56, 189, 248, 0.24)");
  fillGrad.addColorStop(1, "rgba(129, 140, 248, 0.02)");
  ctx.fillStyle = fillGrad;
  ctx.fill();

  // Control dots
  pts.forEach((p) => {
    ctx.beginPath();
    ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
    ctx.fillStyle = "#eef2ff";
    ctx.fill();
  });
}

function populateEqPresets() {
  const select = document.getElementById("eqPresetSelect");
  select.innerHTML = "";
  const builtIn = appState.presets.eq_presets || {};
  Object.entries(builtIn).forEach(([key, p]) => {
    const opt = document.createElement("option");
    opt.value = key;
    opt.textContent = p.name;
    select.appendChild(opt);
  });

  const custom = appState.userConfig.custom_presets || {};
  Object.entries(custom).forEach(([key, p]) => {
    const opt = document.createElement("option");
    opt.value = `custom:${key}`;
    opt.textContent = `★ ${p.name}`;
    select.appendChild(opt);
  });

  const customOpt = document.createElement("option");
  customOpt.value = "custom";
  customOpt.textContent = "Custom (Unsaved)";
  select.appendChild(customOpt);

  select.value = appState.eq.preset || "flat";
}

function loadEqPreset(presetKey, autoApply = true) {
  let data = null;
  if (presetKey.startsWith("custom:")) {
    const k = presetKey.slice(7);
    data = (appState.userConfig.custom_presets || {})[k];
  } else {
    data = (appState.presets.eq_presets || {})[presetKey];
  }
  if (!data) return;
  appState.eq.preset = presetKey;
  appState.eq.preamp = data.preamp ?? 0;
  appState.eq.bass = data.bass ?? 0;
  appState.eq.treble = data.treble ?? 0;
  appState.eq.bands = [...(data.bands || [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])];
  updateEqLabelsAndPreview();
  if (autoApply && appState.eq.enabled) {
    applySystemEq();
  }
}

async function applySystemEq(opts = {}) {
  const activeDev = getSelectedDevice();
  const payload = {
    enabled: appState.eq.enabled,
    preset: appState.eq.preset,
    preamp: appState.eq.preamp,
    bass: appState.eq.bass,
    treble: appState.eq.treble,
    bands: appState.eq.bands,
    target_sink: activeDev ? activeDev.sink_name : null,
  };
  document.getElementById("systemEqToggle").checked = appState.eq.enabled;
  const res = await api("/api/eq/apply", "POST", payload);
  document.getElementById("eqStatusText").textContent = res.message || (res.enabled ? "System EQ active" : "Bypassed");
  if (!opts.silent) {
    toast(res.message || "EQ updated");
  }
}

function getSelectedDevice() {
  return appState.devices.find((d) => d.id === appState.selectedDeviceId) || appState.devices.find((d) => d.connected) || appState.devices[0] || null;
}

function matchProfileForDevice(device) {
  if (!device) return "generic";
  const name = (device.name || "").toLowerCase();
  const profiles = appState.presets.device_profiles || [];
  for (const prof of profiles) {
    if ((prof.match_keywords || []).some((kw) => name.includes(kw.toLowerCase()))) {
      return prof.id;
    }
  }
  return "generic";
}

function getBrandForDevice(device) {
  const pid = matchProfileForDevice(device);
  const prof = (appState.presets.device_profiles || []).find((p) => p.id === pid);
  return prof ? prof.brand : "Bluetooth";
}

function renderDevices() {
  const list = document.getElementById("deviceList");
  if (!appState.devices.length) {
    list.innerHTML = `<div class="empty-state">No paired Bluetooth audio devices found. Pair your headphones in OS Bluetooth settings, then click ↻.</div>`;
    return;
  }

  if (!appState.selectedDeviceId) {
    const conn = appState.devices.find((d) => d.connected) || appState.devices[0];
    appState.selectedDeviceId = conn.id;
    appState.selectedProfileId = matchProfileForDevice(conn);
  }

  list.innerHTML = "";
  appState.devices.forEach((dev) => {
    const card = document.createElement("div");
    card.className = `device-card ${dev.id === appState.selectedDeviceId ? "selected" : ""}`;
    const batStr = dev.battery !== null && dev.battery !== undefined ? `${dev.battery}%` : "N/A";
    const brand = getBrandForDevice(dev);
    card.innerHTML = `
      <div class="device-card-top">
        <span class="device-name">${escapeHtml(dev.name)}</span>
        <span class="badge">${dev.connected ? "Connected" : "Paired"}</span>
      </div>
      <div class="device-meta">
        <span>${escapeHtml(brand)} • 🔋 ${batStr} • ${escapeHtml(dev.codec || "BT")}</span>
        <button class="btn-secondary btn-sm conn-btn">${dev.connected ? "Disconnect" : "Connect"}</button>
      </div>
    `;
    card.addEventListener("click", (e) => {
      if (e.target.classList.contains("conn-btn")) return;
      appState.selectedDeviceId = dev.id;
      appState.selectedProfileId = matchProfileForDevice(dev);
      renderHeroCard();
      renderDevices();
      renderDeviceControl();
      renderModes();
      renderSavedMappings();
    });
    card.querySelector(".conn-btn").addEventListener("click", async (e) => {
      e.stopPropagation();
      const endpoint = dev.connected ? "/api/devices/disconnect" : "/api/devices/connect";
      toast(`${dev.connected ? "Disconnecting" : "Connecting"} ${dev.name}...`);
      const res = await api(endpoint, "POST", { mac: dev.mac });
      toast(res.message || "Done");
      await refreshStatus();
    });
    list.appendChild(card);
  });

  // Update Topbar Pill
  const active = appState.devices.find((d) => d.connected) || getSelectedDevice();
  const pill = document.getElementById("activeDevicePill");
  const batBadge = document.getElementById("activeDeviceBattery");
  const codecBadge = document.getElementById("activeDeviceCodec");
  if (active && active.connected) {
    pill.classList.remove("offline");
    document.getElementById("activeDeviceName").textContent = active.name;
    if (active.battery !== null && active.battery !== undefined) {
      batBadge.textContent = `🔋 ${active.battery}%`;
      batBadge.classList.remove("hidden");
    } else {
      batBadge.classList.add("hidden");
    }
    codecBadge.textContent = active.codec || "BT";
    codecBadge.classList.remove("hidden");
  } else {
    pill.classList.add("offline");
    document.getElementById("activeDeviceName").textContent = "No Device Connected";
    batBadge.classList.add("hidden");
    codecBadge.classList.add("hidden");
  }
}

function renderDeviceControl() {
  const dev = getSelectedDevice();
  const profSelect = document.getElementById("deviceProfileSelect");
  const profiles = appState.presets.device_profiles || [];
  profSelect.innerHTML = "";
  profiles.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = `${p.brand} — ${p.model}`;
    profSelect.appendChild(opt);
  });
  profSelect.value = appState.selectedProfileId;

  const selectedProf = profiles.find((p) => p.id === appState.selectedProfileId) || profiles[profiles.length - 1];
  document.getElementById("profileNotes").textContent = selectedProf ? selectedProf.notes : "";

  const volSlider = document.getElementById("volumeSlider");
  const volLabel = document.getElementById("volumeValue");
  const audioProfGroup = document.getElementById("audioProfileGroup");
  const audioProfSelect = document.getElementById("audioProfileSelect");

  if (dev) {
    volSlider.value = dev.volume ?? 100;
    volLabel.textContent = `${dev.volume ?? 100}%`;
    document.getElementById("muteBtn").textContent = dev.muted ? "🔇" : "🔊";

    if (dev.profiles && dev.profiles.length) {
      audioProfGroup.classList.remove("hidden");
      audioProfSelect.innerHTML = "";
      dev.profiles.forEach((pr) => {
        const opt = document.createElement("option");
        opt.value = pr.name;
        opt.textContent = pr.description || pr.name;
        if (pr.active) opt.selected = true;
        audioProfSelect.appendChild(opt);
      });
    } else {
      audioProfGroup.classList.add("hidden");
    }
  }
}

function renderModes() {
  const profiles = appState.presets.device_profiles || [];
  const prof = profiles.find((p) => p.id === appState.selectedProfileId) || profiles[profiles.length - 1];
  const acousticGrid = document.getElementById("acousticModesGrid");
  const perfGrid = document.getElementById("performanceModesGrid");
  acousticGrid.innerHTML = "";
  perfGrid.innerHTML = "";

  if (!prof) return;
  const dev = getSelectedDevice();
  const devKey = dev ? (dev.mac || dev.name) : "global";
  const mapped = (appState.userConfig.ble_mappings || {})[devKey] || {};

  prof.modes.forEach((mode) => {
    const card = document.createElement("button");
    const isAcoustic = mode.group === "acoustic";
    const isActive = isAcoustic ? appState.activeAcousticMode === mode.id : appState.activePerfMode === mode.id;
    card.className = `mode-card ${isActive ? "active" : ""}`;
    const hasBleMapping = Boolean(mapped[mode.id]);
    card.innerHTML = `
      <span class="mode-title">${escapeHtml(mode.label)} ${hasBleMapping ? "📡" : ""}</span>
      <span class="mode-desc">${escapeHtml(mode.description)}</span>
    `;
    card.addEventListener("click", () => activateMode(mode));
    if (isAcoustic) acousticGrid.appendChild(card);
    else perfGrid.appendChild(card);
  });
}

async function activateMode(mode) {
  if (mode.group === "acoustic") {
    appState.activeAcousticMode = mode.id;
    renderModes();
    const dev = getSelectedDevice();
    const devKey = dev ? (dev.mac || dev.name) : "global";
    const mapping = ((appState.userConfig.ble_mappings || {})[devKey] || {})[mode.id];
    if (mapping && appState.bleServer && appState.bleServer.connected) {
      await sendBleHex(mapping.charUuid, mapping.hex);
      toast(`Sent ${mode.label} command to headphone via BLE`);
    } else if (mapping) {
      toast(`Connect your headphone in the "BLE GATT Mapper" tab to send ${mode.label} over BLE.`);
    } else {
      toast(`${mode.label}: Your headphone uses a proprietary vendor protocol for hardware ANC. Use the physical ANC button on your headphone (or map its BLE command in BLE Mapper).`);
    }
    return;
  }

  // Performance mode (Universal software mode!)
  appState.activePerfMode = mode.id;
  renderModes();
  if (mode.eq_preset) {
    appState.eq.enabled = true;
    loadEqPreset(mode.eq_preset, false);
    document.getElementById("eqPresetSelect").value = mode.eq_preset;
    await applySystemEq();
  }
  if (mode.latency) {
    const latRes = await api("/api/mode/latency", "POST", { mode: mode.latency });
    if (latRes.message) toast(latRes.message);
  }
}

// --- Web Audio Real-time Preview & Visualizer ---
function ensureAudioGraph() {
  if (audioCtx) return;
  const AudioContextCls = window.AudioContext || window.webkitAudioContext;
  audioCtx = new AudioContextCls();
  preampGain = audioCtx.createGain();
  analyser = audioCtx.createAnalyser();
  analyser.fftSize = 128;

  bassFilter = audioCtx.createBiquadFilter();
  bassFilter.type = "lowshelf";
  bassFilter.frequency.value = 90;

  trebleFilter = audioCtx.createBiquadFilter();
  trebleFilter.type = "highshelf";
  trebleFilter.frequency.value = 10000;

  bandFilters = EQ_FREQS.map((freq) => {
    const f = audioCtx.createBiquadFilter();
    f.type = "peaking";
    f.frequency.value = freq;
    f.Q.value = 1.41;
    return f;
  });

  let node = preampGain;
  node.connect(bassFilter);
  node = bassFilter;
  bandFilters.forEach((f) => {
    node.connect(f);
    node = f;
  });
  node.connect(trebleFilter);
  trebleFilter.connect(analyser);
  analyser.connect(audioCtx.destination);

  syncWebAudioEq();
  drawVisualizer();
}

function syncWebAudioEq() {
  if (!audioCtx) return;
  preampGain.gain.value = Math.pow(10, appState.eq.preamp / 20);
  bassFilter.gain.value = appState.eq.bass;
  trebleFilter.gain.value = appState.eq.treble;
  appState.eq.bands.forEach((g, idx) => {
    if (bandFilters[idx]) bandFilters[idx].gain.value = g;
  });
}

function stopTestAudio() {
  if (activeSourceCleanup) {
    activeSourceCleanup();
    activeSourceCleanup = null;
  }
}

function playSynthPad() {
  stopTestAudio();
  ensureAudioGraph();
  if (audioCtx.state === "suspended") audioCtx.resume();
  const freqs = [110, 164.81, 220, 277.18, 329.63];
  const oscs = freqs.map((f) => {
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.type = "sawtooth";
    o.frequency.value = f;
    g.gain.value = 0.04;
    o.connect(g);
    g.connect(preampGain);
    o.start();
    return o;
  });
  activeSourceCleanup = () => oscs.forEach((o) => { try { o.stop(); } catch {} });
}

function playBassGroove() {
  stopTestAudio();
  ensureAudioGraph();
  if (audioCtx.state === "suspended") audioCtx.resume();
  const notes = [55, 55, 73.42, 65.41, 82.41, 55, 98, 73.42];
  let step = 0;
  const interval = setInterval(() => {
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.type = "triangle";
    o.frequency.value = notes[step % notes.length];
    g.gain.setValueAtTime(0.28, audioCtx.currentTime);
    g.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.24);
    o.connect(g);
    g.connect(preampGain);
    o.start();
    o.stop(audioCtx.currentTime + 0.25);
    step++;
  }, 260);
  activeSourceCleanup = () => clearInterval(interval);
}

function drawVisualizer() {
  const canvas = document.getElementById("visualizerCanvas");
  const ctx = canvas.getContext("2d");
  const data = new Uint8Array(analyser ? analyser.frequencyBinCount : 64);

  function frame() {
    animFrameId = requestAnimationFrame(frame);
    ctx.fillStyle = "#080c13";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (!analyser) return;
    analyser.getByteFrequencyData(data);
    const barW = (canvas.width / data.length) - 2;
    for (let i = 0; i < data.length; i++) {
      const h = (data[i] / 255) * (canvas.height - 10);
      const grad = ctx.createLinearGradient(0, canvas.height - h, 0, canvas.height);
      grad.addColorStop(0, "#38bdf8");
      grad.addColorStop(1, "#818cf8");
      ctx.fillStyle = grad;
      ctx.fillRect(i * (barW + 2), canvas.height - h, barW, h);
    }
  }
  if (!animFrameId) frame();
}

// --- Web Bluetooth GATT Explorer & Mapper ---
async function connectBleDevice() {
  if (!navigator.bluetooth) {
    document.getElementById("bleWarning").classList.remove("hidden");
    toast("Web Bluetooth is not supported in this browser.");
    return;
  }
  try {
    const device = await navigator.bluetooth.requestDevice({
      acceptAllDevices: true,
      optionalServices: [
        "battery_service",
        "device_information",
        "generic_access",
        "0000180f-0000-1000-8000-00805f9b34fb",
        "0000ae00-0000-1000-8000-00805f9b34fb",
        "0000ff00-0000-1000-8000-00805f9b34fb",
        "0000fe00-0000-1000-8000-00805f9b34fb",
      ],
    });
    appState.bleDevice = device;
    appState.bleServer = await device.gatt.connect();
    document.getElementById("bleConnBadge").textContent = `BLE: ${device.name || "Connected"}`;
    document.getElementById("bleDisconnectBtn").classList.remove("hidden");

    const services = await appState.bleServer.getPrimaryServices();
    const container = document.getElementById("bleServicesContainer");
    container.innerHTML = "";
    appState.bleCharacteristics.clear();

    if (!services.length) {
      container.innerHTML = `<div class="empty-state">No accessible GATT services exposed over Web Bluetooth for this device.</div>`;
      return;
    }

    for (const svc of services) {
      const svcCard = document.createElement("div");
      svcCard.className = "ble-service-card";
      svcCard.innerHTML = `<div><strong>Service:</strong> <span class="mono">${svc.uuid}</span></div>`;
      const chars = await svc.getCharacteristics();
      for (const ch of chars) {
        appState.bleCharacteristics.set(ch.uuid, ch);
        const row = document.createElement("div");
        row.className = "ble-char-row";
        const props = [];
        if (ch.properties.read) props.push("READ");
        if (ch.properties.write || ch.properties.writeWithoutResponse) props.push("WRITE");
        if (ch.properties.notify) props.push("NOTIFY");

        row.innerHTML = `
          <div>
            <div class="mono">${ch.uuid}</div>
            <div class="hint-text">${props.join(" • ")}</div>
          </div>
          <div class="preset-actions">
            ${ch.properties.read ? `<button class="btn-secondary btn-sm read-btn">Read</button>` : ""}
            ${(ch.properties.write || ch.properties.writeWithoutResponse) ? `
              <input class="hex-input" placeholder="e.g. 01 02 FF" />
              <button class="btn-primary btn-sm write-btn">Send Hex</button>
              <button class="btn-secondary btn-sm map-btn">Map to Mode</button>
            ` : ""}
          </div>
        `;
        if (ch.properties.read) {
          row.querySelector(".read-btn").addEventListener("click", async () => {
            const val = await ch.readValue();
            const hex = Array.from(new Uint8Array(val.buffer)).map((b) => b.toString(16).padStart(2, "0")).join(" ");
            toast(`Read ${ch.uuid.slice(4, 8)}: ${hex}`);
          });
        }
        if (ch.properties.write || ch.properties.writeWithoutResponse) {
          const hexInput = row.querySelector(".hex-input");
          row.querySelector(".write-btn").addEventListener("click", () => sendBleHex(ch.uuid, hexInput.value));
          row.querySelector(".map-btn").addEventListener("click", () => mapBleCommand(ch.uuid, hexInput.value));
        }
        svcCard.appendChild(row);
      }
      container.appendChild(svcCard);
    }
    toast(`Connected BLE GATT: ${device.name || "Device"}`);
  } catch (err) {
    toast(`BLE Error: ${err.message}`);
  }
}

async function sendBleHex(charUuid, hexString) {
  const ch = appState.bleCharacteristics.get(charUuid);
  if (!ch) {
    toast("Characteristic not connected.");
    return;
  }
  const clean = hexString.replace(/[^0-9a-fA-F]/g, "");
  if (!clean || clean.length % 2 !== 0) {
    toast("Enter valid even-length hex bytes (e.g. 01 02 FF).");
    return;
  }
  const bytes = new Uint8Array(clean.match(/.{1,2}/g).map((b) => parseInt(b, 16)));
  if (ch.properties.writeWithoutResponse) {
    await ch.writeValueWithoutResponse(bytes);
  } else {
    await ch.writeValue(bytes);
  }
  toast(`Sent [${clean}] to ${charUuid.slice(4, 8)}`);
}

async function mapBleCommand(charUuid, hexString) {
  const modeId = prompt("Enter Mode ID to bind (e.g. anc_on, ambient, normal, gaming):", "anc_on");
  if (!modeId || !hexString.trim()) return;
  const dev = getSelectedDevice();
  const devKey = dev ? (dev.mac || dev.name) : "global";
  const mappings = appState.userConfig.ble_mappings || {};
  if (!mappings[devKey]) mappings[devKey] = {};
  mappings[devKey][modeId.trim()] = { charUuid, hex: hexString.trim() };
  appState.userConfig.ble_mappings = mappings;
  await api("/api/config/save", "POST", { ble_mappings: mappings });
  renderModes();
  renderSavedMappings();
  toast(`Mapped ${modeId} -> ${hexString}`);
}

function renderSavedMappings() {
  const dev = getSelectedDevice();
  const devKey = dev ? (dev.mac || dev.name) : "global";
  const mapped = (appState.userConfig.ble_mappings || {})[devKey] || {};
  const list = document.getElementById("savedMappingsList");
  const entries = Object.entries(mapped);
  if (!entries.length) {
    list.innerHTML = `<div class="empty-state">No custom BLE commands mapped for this device yet.</div>`;
    return;
  }
  list.innerHTML = "";
  entries.forEach(([modeId, info]) => {
    const row = document.createElement("div");
    row.className = "ble-char-row";
    row.innerHTML = `
      <div><strong>${escapeHtml(modeId)}</strong> → <span class="mono">${escapeHtml(info.hex)}</span>
        <div class="hint-text">${escapeHtml(info.charUuid)}</div>
      </div>
      <button class="btn-danger btn-sm del-map-btn">Remove</button>
    `;
    row.querySelector(".del-map-btn").addEventListener("click", async () => {
      delete appState.userConfig.ble_mappings[devKey][modeId];
      await api("/api/config/save", "POST", { ble_mappings: appState.userConfig.ble_mappings });
      renderModes();
      renderSavedMappings();
      toast(`Removed mapping for ${modeId}`);
    });
    list.appendChild(row);
  });
}

function escapeHtml(str) {
  return String(str || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

let isInitialLoad = true;

async function refreshStatus() {
  const data = await api("/api/status");
  appState.system = data.system || {};
  appState.capabilities = data.capabilities || {};
  appState.devices = data.devices || [];
  appState.presets = data.presets || {};
  appState.userConfig = data.user_config || {};

  document.getElementById("osBadge").textContent = `${appState.system.os || "OS"} • ${appState.capabilities.audio_server || "Audio"}`;

  if (isInitialLoad) {
    isInitialLoad = false;
    const lastEq = appState.userConfig.last_eq || {};
    if (lastEq.bands && lastEq.bands.length === 10) {
      appState.eq = {
        enabled: Boolean(appState.capabilities.eq_active),
        preset: lastEq.preset || "boat_signature",
        preamp: lastEq.preamp ?? 0,
        bass: lastEq.bass ?? 0,
        treble: lastEq.treble ?? 0,
        bands: lastEq.bands,
      };
    }
    populateEqPresets();
    updateEqLabelsAndPreview();
  }

  document.getElementById("systemEqToggle").checked = Boolean(appState.capabilities.eq_active);
  renderHeroCard();
  renderDevices();
  renderDeviceControl();
  renderModes();
  renderSavedMappings();
}

function renderHeroCard() {
  const dev = getSelectedDevice();
  const nameEl = document.getElementById("heroDeviceName");
  const subEl = document.getElementById("heroDeviceSub");
  const brandBadge = document.getElementById("heroBrandBadge");
  const codecBadge = document.getElementById("heroCodecBadge");
  const stateBadge = document.getElementById("heroStateBadge");
  const batText = document.getElementById("heroBatteryText");
  const batArc = document.getElementById("batteryArc");
  const quickBox = document.getElementById("heroQuickActions");

  if (!dev) {
    nameEl.textContent = "No Bluetooth Device Found";
    stateBadge.textContent = "Offline";
    stateBadge.className = "badge status-off";
    batText.textContent = "--%";
    batArc.style.strokeDashoffset = "251.2";
    quickBox.innerHTML = "";
    return;
  }

  const brand = getBrandForDevice(dev);
  nameEl.textContent = dev.name;
  subEl.textContent = `${dev.mac || "Bluetooth Audio"} • ${dev.active_profile || "A2DP"}`;
  brandBadge.textContent = brand;
  codecBadge.textContent = dev.codec || "BT";
  stateBadge.textContent = dev.connected ? "Connected" : "Paired";
  stateBadge.className = `badge ${dev.connected ? "status-on" : "status-off"}`;

  const bat = dev.battery;
  if (bat !== null && bat !== undefined) {
    batText.textContent = `${bat}%`;
    const offset = 251.2 - (251.2 * Math.max(0, Math.min(100, bat))) / 100;
    batArc.style.strokeDashoffset = offset.toFixed(1);
    batArc.style.stroke = bat <= 20 ? "#f87171" : bat <= 45 ? "#fbbf24" : "#34d399";
  } else {
    batText.textContent = "--%";
    batArc.style.strokeDashoffset = "251.2";
  }

  const profiles = appState.presets.device_profiles || [];
  const prof = profiles.find((p) => p.id === appState.selectedProfileId) || profiles[profiles.length - 1];
  quickBox.innerHTML = "";
  if (prof) {
    prof.modes.filter((m) => m.group === "performance").slice(0, 4).forEach((m) => {
      const btn = document.createElement("button");
      btn.className = `quick-pill ${appState.activePerfMode === m.id ? "active" : ""}`;
      btn.textContent = m.label;
      btn.addEventListener("click", () => activateMode(m));
      quickBox.appendChild(btn);
    });
  }
}

function bindEvents() {
  document.getElementById("refreshBtn").addEventListener("click", () => {
    refreshStatus();
    toast("Devices refreshed");
  });

  document.getElementById("systemEqToggle").addEventListener("change", (e) => {
    appState.eq.enabled = e.target.checked;
    applySystemEq();
  });

  document.getElementById("applyEqBtn").addEventListener("click", () => {
    appState.eq.enabled = true;
    applySystemEq();
  });

  document.getElementById("resetEqBtn").addEventListener("click", () => {
    loadEqPreset("flat", true);
    document.getElementById("eqPresetSelect").value = "flat";
  });

  document.getElementById("eqPresetSelect").addEventListener("change", (e) => {
    if (e.target.value !== "custom") {
      loadEqPreset(e.target.value, document.getElementById("autoApplyCheck").checked);
    }
  });

  document.getElementById("savePresetBtn").addEventListener("click", async () => {
    const name = prompt("Name your custom EQ preset:");
    if (!name) return;
    const key = name.toLowerCase().replace(/[^a-z0-9]+/g, "_");
    const custom = appState.userConfig.custom_presets || {};
    custom[key] = {
      name,
      preamp: appState.eq.preamp,
      bass: appState.eq.bass,
      treble: appState.eq.treble,
      bands: [...appState.eq.bands],
    };
    appState.userConfig.custom_presets = custom;
    await api("/api/config/save", "POST", { custom_presets: custom });
    populateEqPresets();
    document.getElementById("eqPresetSelect").value = `custom:${key}`;
    toast(`Saved preset "${name}"`);
  });

  ["preamp", "bass", "treble"].forEach((key) => {
    const sl = document.getElementById(`${key}Slider`);
    sl.addEventListener("input", () => {
      appState.eq[key] = parseFloat(sl.value);
      appState.eq.preset = "custom";
      document.getElementById("eqPresetSelect").value = "custom";
      updateEqLabelsAndPreview();
      scheduleLiveEqApply();
    });
  });

  document.getElementById("deviceProfileSelect").addEventListener("change", (e) => {
    appState.selectedProfileId = e.target.value;
    renderDeviceControl();
    renderModes();
  });

  document.getElementById("audioProfileSelect").addEventListener("change", async (e) => {
    const dev = getSelectedDevice();
    if (!dev) return;
    const res = await api("/api/devices/profile", "POST", {
      card_name: dev.card_name,
      profile: e.target.value,
    });
    toast(res.message || "Audio profile updated");
    setTimeout(refreshStatus, 500);
  });

  document.getElementById("bestCodecBtn").addEventListener("click", async () => {
    const dev = getSelectedDevice();
    if (!dev || !dev.profiles || !dev.profiles.length) {
      toast("No switchable codec profiles for this device.");
      return;
    }
    const rank = (name, desc) => {
      const s = `${name} ${desc}`.toLowerCase();
      if (s.includes("ldac")) return 100;
      if (s.includes("aptx-hd") || s.includes("aptx_hd")) return 90;
      if (s.includes("aptx")) return 80;
      if (s.includes("aac")) return 70;
      if (s.includes("sbc-xq") || s.includes("sbc_xq")) return 60;
      if (s.includes("a2dp")) return 50;
      return 10;
    };
    const best = [...dev.profiles].sort((a, b) => rank(b.name, b.description) - rank(a.name, a.description))[0];
    if (!best) return;
    const res = await api("/api/devices/profile", "POST", {
      card_name: dev.card_name,
      profile: best.name,
    });
    toast(res.ok ? `Switched to best codec: ${best.description}` : (res.message || "Failed"));
    setTimeout(refreshStatus, 500);
  });

  let volInFlight = false;
  let volPending = null;
  async function sendLiveVolume(vol) {
    if (volInFlight) {
      volPending = vol;
      return;
    }
    volInFlight = true;
    try {
      let next = vol;
      while (next !== null) {
        volPending = null;
        const dev = getSelectedDevice();
        await api("/api/audio/volume", "POST", {
          sink_name: dev ? (dev.sink_name || "") : "",
          volume: next,
        });
        next = volPending;
      }
    } finally {
      volInFlight = false;
    }
  }

  document.getElementById("volumeSlider").addEventListener("input", (e) => {
    const vol = parseInt(e.target.value, 10);
    document.getElementById("volumeValue").textContent = `${vol}%`;
    sendLiveVolume(vol);
  });

  document.getElementById("muteBtn").addEventListener("click", async () => {
    const dev = getSelectedDevice();
    if (!dev) return;
    await api("/api/audio/mute", "POST", { sink_name: dev.sink_name, muted: !dev.muted });
    refreshStatus();
  });

  document.getElementById("playChordBtn").addEventListener("click", playSynthPad);
  document.getElementById("playBassBtn").addEventListener("click", playBassGroove);
  document.getElementById("stopAudioBtn").addEventListener("click", stopTestAudio);

  document.getElementById("audioFileInput").addEventListener("change", (e) => {
    const file = e.target.files[0];
    if (!file) return;
    stopTestAudio();
    ensureAudioGraph();
    if (audioCtx.state === "suspended") audioCtx.resume();
    const objectUrl = URL.createObjectURL(file);
    const audioEl = new Audio(objectUrl);
    audioEl.crossOrigin = "anonymous";
    const src = audioCtx.createMediaElementSource(audioEl);
    src.connect(preampGain);
    audioEl.play();
    activeSourceCleanup = () => {
      audioEl.pause();
      audioEl.src = "";
      URL.revokeObjectURL(objectUrl);
    };
    e.target.value = "";
    toast(`Playing ${file.name}`);
  });

  document.getElementById("bleConnectBtn").addEventListener("click", connectBleDevice);
  document.getElementById("bleDisconnectBtn").addEventListener("click", () => {
    if (appState.bleServer && appState.bleServer.connected) {
      appState.bleServer.disconnect();
    }
    document.getElementById("bleConnBadge").textContent = "BLE: Disconnected";
    document.getElementById("bleDisconnectBtn").classList.add("hidden");
    toast("BLE disconnected");
  });

  if (!navigator.bluetooth) {
    document.getElementById("bleWarning").classList.remove("hidden");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  initTabs();
  buildEqSliders();
  bindEvents();
  await refreshStatus();
});

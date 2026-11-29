const HINTS = {
  fluide: "Huit images par seconde. À choisir si le Wi-Fi est chargé.",
  net: "Quatorze images par seconde. Le bon réglage sur un réseau local.",
  fin: "Vingt images par seconde, plus de détail. Mieux en filaire.",
};

const ui = {
  screen: "home",
  profile: "net",
  controlTouched: false,
  keys: false,
  announced: "",
  wasRunning: false,
  wasLive: false,
  liveControlSynced: false,
  answering: false,
  localViewerError: "",
};

let state = null;
let ws = null;
let reconnectTimer = 0;
let lastHost = null;
let lastViewer = null;
let hostGen = 0;
let viewGen = 0;
let moveTimer = 0;
let moveQueued = null;

const $ = (id) => document.getElementById(id);

function prettyCode(code) {
  const raw = (code || "").toUpperCase();
  if (raw.length === 6) return `${raw.slice(0, 3)} ${raw.slice(3)}`;
  return raw;
}

function formatFps(fps) {
  if (!fps) return "— img/s";
  const value = fps < 10 ? fps.toFixed(1).replace(".", ",") : String(Math.round(fps));
  return `${value} img/s`;
}

function formatRate(kbps) {
  if (!kbps || kbps < 1) return "—";
  if (kbps >= 1000) return `${(kbps / 1000).toFixed(1).replace(".", ",")} Mbit/s`;
  return `${Math.round(kbps)} kbit/s`;
}

function isLocal(value) {
  const host = value.trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!host) return false;
  if (host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "0.0.0.0") return true;
  return (state?.ips || []).some((ip) => ip.toLowerCase() === host);
}

function announce(text) {
  if (!text || ui.announced === text) return;
  ui.announced = text;
  $("live-region").textContent = text;
}

async function api(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Visavis": "1" },
    body: JSON.stringify(body ?? {}),
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok) throw new Error(data.error || "La demande a échoué.");
  if (data.state) applyState(data.state);
  return data;
}

function show(screen) {
  ui.screen = screen;
  if (!state) {
    $("screen-home").hidden = screen !== "home";
    $("screen-host").hidden = screen !== "host";
    $("screen-viewer").hidden = screen !== "viewer";
    return;
  }
  render();
}

function applyState(next) {
  state = next;
  render();
}

function render() {
  if (!state) return;
  const live = ui.screen === "viewer" && state.viewer.status === "live";
  document.body.dataset.live = live ? "1" : "0";
  $("screen-home").hidden = ui.screen !== "home";
  $("screen-host").hidden = ui.screen !== "host";
  $("screen-viewer").hidden = ui.screen !== "viewer";
  const viewerMode = live ? "live" : (state.viewer.status === "connecting" || state.viewer.status === "pending") && ui.screen === "viewer" ? "wait" : "form";
  $("screen-viewer").dataset.mode = ui.screen === "viewer" ? viewerMode : "";
  $("top-meta").textContent = `${state.hostname} · liaison directe`;
  $("version").textContent = `Visavis ${state.version}`;
  document.title = live ? "Visavis — Session" : ui.screen === "host" ? "Visavis — Partager" : ui.screen === "viewer" ? "Visavis — Contrôler" : "Visavis";

  renderHome();
  renderHost();
  renderViewer();
  syncDialog();
  if (state.host.running) paintHost();
  if (live) {
    paintViewer();
    requestAnimationFrame(paintViewer);
  }
}

function renderHome() {
  $("home-host").hidden = !state.host.running;
  const activeView = ["connecting", "pending", "live"].includes(state.viewer.status);
  $("home-viewer").hidden = !activeView;
  if (state.viewer.status === "live") {
    $("home-viewer-text").textContent = state.viewer.peer
      ? `Vous êtes sur l'écran de ${state.viewer.peer}.`
      : "Vous êtes sur l'écran distant.";
  } else if (activeView) {
    $("home-viewer-text").textContent = "Une connexion est en cours.";
  }
}

function renderHost() {
  const running = state.host.running;
  $("host-setup").hidden = running;
  $("host-session").hidden = !running;
  if (ui.wasRunning && !running) clearHostFrame();
  ui.wasRunning = running;
  const message = state.host.error || "";
  $("host-error").hidden = !message;
  $("host-error").textContent = message;
  for (const button of document.querySelectorAll(".segment button")) {
    button.setAttribute("aria-pressed", button.dataset.profile === ui.profile ? "true" : "false");
  }
  $("profile-hint").textContent = HINTS[ui.profile];
  renderAddressBox($("setup-addrs"), setupPort(), $("setup-addrs").dataset, false);
  if (!running) return;
  $("session-code").textContent = prettyCode(state.host.code);
  $("host-peer-line").textContent = hostLine(state.host);
  $("host-dot").className = `dot ${state.host.status === "live" ? "live" : state.host.status === "listening" || state.host.status === "pending" ? "wait" : ""}`;
  $("host-mode").textContent = state.host.control
    ? "Souris et clavier autorisés."
    : "Écran seulement, sans prise de contrôle.";
  if (state.host.status === "live" && state.host.fps) {
    const screen = state.host.screen ? ` · ${state.host.screen}` : "";
    $("host-stats").textContent = `${formatFps(state.host.fps)} · ${formatRate(state.host.kbps)}${screen}`;
  } else if (state.host.screen) {
    $("host-stats").textContent = `Écran ${state.host.screen}`;
  } else {
    $("host-stats").textContent = "Préparation de l'aperçu…";
  }
  renderAddressBox($("addr-list"), state.host.port, $("addr-list").dataset, true);
  if (state.host.status === "live") announce(`Session avec ${state.host.peer || "l'autre PC"}.`);
  else if (state.host.status === "listening") announce("En attente d'une connexion.");
  else if (state.host.status === "pending") announce(`Demande de ${state.host.pending?.name || "un PC"}.`);
}

function hostLine(host) {
  if (host.status === "live") return host.peer ? `Session avec ${host.peer}` : "Session en cours";
  if (host.status === "pending") return "Demande à examiner";
  if (host.status === "listening") return "En attente d'une connexion";
  if (host.status === "error") return "Le partage s'est arrêté";
  return "";
}

function setupPort() {
  const port = Number($("host-port").value);
  return Number.isInteger(port) && port > 0 ? port : 47520;
}

function renderAddressBox(box, port, memory, copy) {
  const ips = state.ips || [];
  const key = `${ips.join(",")}:${port}:${copy}`;
  if (memory.key === key) return;
  memory.key = key;
  box.replaceChildren();
  if (!ips.length) {
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = "Aucune adresse locale trouvée. L'autre PC doit être celui-ci, ou un tunnel doit viser ce port.";
    box.append(note);
    return;
  }
  for (const ip of ips) {
    const row = document.createElement("div");
    row.className = "addr";
    const code = document.createElement("code");
    code.textContent = `${ip}:${port}`;
    row.append(code);
    if (copy) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn tiny";
      button.textContent = "Copier";
      button.addEventListener("click", () => copyText(`${ip}:${port}`, button));
      row.append(button);
    }
    box.append(row);
  }
}

function renderViewer() {
  const status = state.viewer.status;
  const showWait = ui.screen === "viewer" && (status === "connecting" || status === "pending");
  const showLive = ui.screen === "viewer" && status === "live";
  $("viewer-setup-wrap").hidden = showWait || showLive;
  $("viewer-wait").hidden = !showWait;
  $("viewer-live").hidden = !showLive;
  if (ui.wasLive && status !== "live") {
    clearViewerFrame();
    $("live-wait").hidden = false;
    ui.keys = false;
  }
  ui.wasLive = status === "live";
  if (status === "connecting") {
    $("wait-title").textContent = "Connexion au PC…";
    $("wait-text").textContent = "On cherche l'ordinateur à cette adresse.";
    announce("Connexion au PC.");
  } else if (status === "pending") {
    $("wait-title").textContent = "En attente d'acceptation";
    $("wait-text").textContent = "La personne devant l'autre PC doit accepter la demande.";
    announce("En attente d'acceptation.");
  }
  const message = state.viewer.error || ui.localViewerError;
  const formVisible = !showWait && !showLive && ui.screen === "viewer";
  $("viewer-error").hidden = !(message && formVisible);
  $("viewer-error").textContent = message || "";
  if ((status === "denied" || status === "error" || status === "closed") && state.viewer.error) {
    announce(state.viewer.error);
  }
  syncLocalWarning();
  if (!showLive) {
    ui.liveControlSynced = false;
    return;
  }
  $("live-peer").textContent = state.viewer.peer ? `Écran de ${state.viewer.peer}` : "Écran distant";
  $("live-latency").textContent = state.viewer.latency_ms == null ? "— ms" : `${state.viewer.latency_ms} ms`;
  $("live-fps").textContent = formatFps(state.viewer.fps);
  const readOnly = !state.viewer.remote_control;
  $("live-control").disabled = readOnly;
  $("readonly-note").hidden = !readOnly;
  if (!ui.liveControlSynced) {
    $("live-control").checked = state.viewer.wants_control && state.viewer.remote_control;
    ui.liveControlSynced = true;
  }
  syncKeys();
  $("stage").classList.toggle("driving", controlSending());
  if (status === "live") announce(`Connecté à ${state.viewer.peer || "l'autre PC"}.`);
}

function syncDialog() {
  const dialog = $("ask");
  const pending = state.host.pending;
  const thisWindowIsViewer = ui.screen === "viewer" && ["connecting", "pending", "live"].includes(state.viewer.status);
  if (!pending || thisWindowIsViewer) {
    if (dialog.open) dialog.close();
    return;
  }
  $("ask-name").textContent = pending.name || "Un PC";
  $("ask-ip").textContent = pending.ip || "une adresse inconnue";
  const left = Math.max(0, Math.ceil(pending.deadline - Date.now() / 1000));
  $("ask-count").textContent = String(left);
  if (!dialog.open) dialog.showModal();
}

function controlSending() {
  return Boolean(
    state
    && state.viewer.status === "live"
    && state.viewer.wants_control
    && state.viewer.remote_control
    && $("live-control").checked,
  );
}

function syncKeys() {
  const on = ui.keys && controlSending();
  $("release-keys").hidden = !on;
  $("key-banner").textContent = on
    ? "Le clavier est envoyé au PC distant."
    : "Cliquez l'image pour envoyer le clavier. Cliquez cette ligne pour le reprendre.";
}

let addressIsLocal = null;

function syncLocalWarning() {
  $("local-warn").hidden = !isLocal($("viewer-host").value);
}

function suggestControl() {
  const value = $("viewer-host").value.trim();
  const local = isLocal(value);
  syncLocalWarning();
  if (ui.controlTouched) return;
  if (!value) {
    $("want-control").checked = false;
    addressIsLocal = null;
    return;
  }
  if (addressIsLocal === local) return;
  addressIsLocal = local;
  $("want-control").checked = !local;
}

async function copyText(text, button) {
  const previous = button.textContent;
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "Copié";
  } catch {
    button.textContent = "À recopier";
  }
  setTimeout(() => {
    button.textContent = previous;
  }, 1200);
}

function drawContain(canvas, bitmap) {
  const parent = canvas.parentElement;
  if (!parent || !bitmap) return;
  const rect = parent.getBoundingClientRect();
  if (rect.width < 2 || rect.height < 2) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const width = Math.round(rect.width * dpr);
  const height = Math.round(rect.height * dpr);
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const scale = Math.min(rect.width / bitmap.width, rect.height / bitmap.height);
  const dw = bitmap.width * scale;
  const dh = bitmap.height * scale;
  const dx = (rect.width - dw) / 2;
  const dy = (rect.height - dh) / 2;
  canvas._fit = { dx, dy, dw, dh };
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = "#0e0f0c";
  ctx.fillRect(0, 0, rect.width, rect.height);
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(bitmap, dx, dy, dw, dh);
}

function paintHost() {
  if (!lastHost || $("screen-host").hidden || $("host-session").hidden) return;
  drawContain($("preview-canvas"), lastHost);
  $("preview-wait").hidden = true;
}

function paintViewer() {
  if (!lastViewer || $("viewer-live").hidden) return;
  drawContain($("remote"), lastViewer);
  $("live-wait").hidden = true;
}

function clearHostFrame() {
  if (lastHost) lastHost.close();
  lastHost = null;
  $("preview-wait").hidden = false;
}

function clearViewerFrame() {
  if (lastViewer) lastViewer.close();
  lastViewer = null;
}

async function handleFrame(buffer) {
  const bytes = new Uint8Array(buffer);
  if (bytes.length < 3) return;
  const kind = bytes[0];
  const mine = kind === 1 ? ++hostGen : ++viewGen;
  const blob = new Blob([bytes.subarray(1)], { type: "image/jpeg" });
  const bitmap = await createImageBitmap(blob);
  if (kind === 1) {
    if (mine !== hostGen) {
      bitmap.close();
      return;
    }
    if (lastHost) lastHost.close();
    lastHost = bitmap;
    paintHost();
    return;
  }
  if (kind === 2) {
    if (mine !== viewGen) {
      bitmap.close();
      return;
    }
    if (lastViewer) lastViewer.close();
    lastViewer = bitmap;
    paintViewer();
    return;
  }
  bitmap.close();
}

function connectSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${proto}//${location.host}/ws`);
  ws = socket;
  socket.binaryType = "blob";
  socket.onmessage = (ev) => {
    if (typeof ev.data === "string") {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.kind === "state" && msg.state) applyState(msg.state);
      } catch {
        /* message ignoré */
      }
      return;
    }
    ev.data.arrayBuffer().then(handleFrame).catch(() => {});
  };
  socket.onclose = () => {
    if (ws === socket) {
      reconnectTimer = window.setTimeout(connectSocket, 800);
    }
  };
}

function sendInput(event) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  if (!state || state.viewer.status !== "live") return;
  ws.send(JSON.stringify({ kind: "input", event }));
}

function imagePoint(ev) {
  const canvas = $("remote");
  const fit = canvas._fit;
  if (!fit) return null;
  const rect = canvas.getBoundingClientRect();
  const x = ev.clientX - rect.left;
  const y = ev.clientY - rect.top;
  const nx = (x - fit.dx) / fit.dw;
  const ny = (y - fit.dy) / fit.dh;
  if (nx < 0 || ny < 0 || nx > 1 || ny > 1) return null;
  return { x: nx, y: ny };
}

function queueMove(point) {
  moveQueued = point;
  if (moveTimer) return;
  sendInput({ t: "move", x: point.x, y: point.y });
  moveTimer = window.setTimeout(() => {
    moveTimer = 0;
    if (!moveQueued) return;
    const latest = moveQueued;
    moveQueued = null;
    sendInput({ t: "move", x: latest.x, y: latest.y });
  }, 20);
}

function placeReticle(ev) {
  const stage = $("stage");
  const rect = stage.getBoundingClientRect();
  const reticle = $("reticle");
  reticle.hidden = false;
  reticle.style.left = `${ev.clientX - rect.left}px`;
  reticle.style.top = `${ev.clientY - rect.top}px`;
}

function buttonName(button) {
  if (button === 2) return "right";
  if (button === 1) return "middle";
  return "left";
}

function sendKey(action, ev) {
  sendInput({
    t: "key",
    a: action,
    key: ev.key,
    code: ev.code,
    ctrl: ev.ctrlKey,
    alt: ev.altKey,
    meta: ev.metaKey,
    shift: ev.shiftKey,
    repeat: ev.repeat,
  });
}

function releaseKeyboard() {
  ui.keys = false;
  syncKeys();
  sendInput({ t: "release" });
}

function bind() {
  $("go-home").addEventListener("click", (ev) => {
    ev.preventDefault();
    show("home");
  });
  $("choose-host").addEventListener("click", () => show("host"));
  $("choose-viewer").addEventListener("click", async () => {
    if (state && ["closed", "denied", "error"].includes(state.viewer.status)) {
      try {
        await api("/api/viewer/disconnect", {});
      } catch (error) {
        showHomeError(error);
      }
    }
    show("viewer");
  });
  $("host-back").addEventListener("click", () => show("home"));
  $("viewer-back").addEventListener("click", () => show("home"));
  $("home-open-host").addEventListener("click", () => show("host"));
  $("home-open-viewer").addEventListener("click", () => show("viewer"));
  $("home-stop-host").addEventListener("click", () => api("/api/host/stop", {}).catch(showHomeError));
  $("home-stop-viewer").addEventListener("click", () => api("/api/viewer/disconnect", {}).catch(showHomeError));

  for (const button of document.querySelectorAll(".segment button")) {
    button.addEventListener("click", () => {
      ui.profile = button.dataset.profile;
      render();
    });
  }
  $("host-port").addEventListener("input", () => {
    $("setup-addrs").dataset.key = "";
    if (state) renderAddressBox($("setup-addrs"), setupPort(), $("setup-addrs").dataset, false);
  });
  $("host-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const button = $("host-start");
    button.disabled = true;
    try {
      await api("/api/host/start", {
        port: setupPort(),
        profile: ui.profile,
        control: $("allow-control").checked,
      });
    } catch (error) {
      $("host-error").hidden = false;
      $("host-error").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  $("copy-code").addEventListener("click", () => {
    if (state?.host?.code) copyText(prettyCode(state.host.code), $("copy-code"));
  });
  $("host-stop").addEventListener("click", async () => {
    try {
      await api("/api/host/stop", {});
    } catch (error) {
      $("host-error").hidden = false;
      $("host-error").textContent = error.message;
    }
  });

  $("viewer-host").addEventListener("input", () => {
    ui.localViewerError = "";
    suggestControl();
  });
  $("viewer-code").addEventListener("input", () => {
    ui.localViewerError = "";
  });
  $("want-control").addEventListener("change", () => {
    ui.controlTouched = true;
  });
  $("viewer-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    ui.localViewerError = "";
    const button = $("viewer-connect");
    button.disabled = true;
    try {
      await api("/api/viewer/connect", {
        host: $("viewer-host").value.trim(),
        port: Number($("viewer-port").value),
        code: $("viewer-code").value,
        control: $("want-control").checked,
      });
    } catch (error) {
      ui.localViewerError = error.message;
      if (state) renderViewer();
    } finally {
      button.disabled = false;
    }
  });
  $("wait-cancel").addEventListener("click", () => api("/api/viewer/disconnect", {}).catch(() => {}));
  $("viewer-stop").addEventListener("click", async () => {
    releaseKeyboard();
    try {
      await api("/api/viewer/disconnect", {});
    } catch (error) {
      ui.localViewerError = error.message;
    }
  });
  $("live-control").addEventListener("change", async () => {
    if (!$("live-control").checked) releaseKeyboard();
    try {
      await api("/api/viewer/control", { on: $("live-control").checked });
    } catch (error) {
      ui.localViewerError = error.message;
    }
    syncKeys();
    $("stage").classList.toggle("driving", controlSending());
  });
  $("key-banner").addEventListener("click", releaseKeyboard);
  $("release-keys").addEventListener("click", releaseKeyboard);

  const canvas = $("remote");
  canvas.addEventListener("contextmenu", (ev) => ev.preventDefault());
  canvas.addEventListener("pointerdown", (ev) => {
    if (!controlSending()) return;
    canvas.setPointerCapture(ev.pointerId);
    ui.keys = true;
    syncKeys();
    const point = imagePoint(ev);
    if (!point) return;
    placeReticle(ev);
    sendInput({ t: "down", b: buttonName(ev.button), x: point.x, y: point.y });
  });
  canvas.addEventListener("pointermove", (ev) => {
    if (!controlSending()) return;
    const point = imagePoint(ev);
    if (!point) {
      $("reticle").hidden = true;
      return;
    }
    placeReticle(ev);
    queueMove(point);
  });
  canvas.addEventListener("pointerup", (ev) => {
    if (!controlSending()) return;
    const point = imagePoint(ev) || { x: 0, y: 0 };
    sendInput({ t: "up", b: buttonName(ev.button), x: point.x, y: point.y });
  });
  canvas.addEventListener("pointerleave", () => {
    $("reticle").hidden = true;
  });
  canvas.addEventListener("wheel", (ev) => {
    if (!controlSending()) return;
    ev.preventDefault();
    const point = imagePoint(ev);
    if (!point) return;
    sendInput({
      t: "wheel",
      x: point.x,
      y: point.y,
      dx: Math.sign(ev.deltaX),
      dy: -Math.sign(ev.deltaY),
    });
  }, { passive: false });

  window.addEventListener("keydown", (ev) => {
    if (!ui.keys || !controlSending()) return;
    const tag = ev.target && ev.target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA") return;
    ev.preventDefault();
    sendKey("down", ev);
  });
  window.addEventListener("keyup", (ev) => {
    if (!ui.keys || !controlSending()) return;
    ev.preventDefault();
    sendKey("up", ev);
  });
  window.addEventListener("blur", () => {
    if (!ui.keys) return;
    releaseKeyboard();
  });

  $("ask-no").addEventListener("click", () => answer(false));
  $("ask-yes").addEventListener("click", () => answer(true));
  $("ask").addEventListener("cancel", (ev) => {
    ev.preventDefault();
    answer(false);
  });

  const observer = new ResizeObserver(() => {
    paintHost();
    paintViewer();
  });
  observer.observe($("preview"));
  observer.observe($("stage"));
  setInterval(() => {
    if (state?.host?.pending && $("ask").open) {
      const left = Math.max(0, Math.ceil(state.host.pending.deadline - Date.now() / 1000));
      $("ask-count").textContent = String(left);
    }
  }, 250);
  setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ kind: "ping" }));
  }, 2000);
}

function showHomeError(error) {
  $("home-error").hidden = false;
  $("home-error").textContent = error.message;
}

async function answer(accept) {
  if (ui.answering) return;
  ui.answering = true;
  try {
    await api("/api/host/answer", { accept });
  } catch (error) {
    if (!String(error.message).includes("Aucune demande")) {
      $("host-error").hidden = false;
      $("host-error").textContent = error.message;
    }
  } finally {
    ui.answering = false;
  }
}

bind();
connectSocket();
fetch("/api/state")
  .then((res) => res.json())
  .then((data) => {
    if (data.state) applyState(data.state);
  })
  .catch(() => {
    $("top-meta").textContent = "Interface injoignable";
  });

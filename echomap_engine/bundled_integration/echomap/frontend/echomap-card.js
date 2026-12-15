/**
 * EchoMap Interactive Lovelace Card (Phase 4 Lot 2).
 * Native ES Web Component rendering real-time SVG floorplan, targets, and visual edit mode.
 */

const SVG_NS = "http://www.w3.org/2000/svg";
const WS_SUBSCRIBE_TYPE = "echomap/subscribe_map";
const WS_SAVE_LAYOUT_TYPE = "echomap/save_layout";

const CARD_STYLES = `
  :host {
    display: block;
    --echomap-wall-bearing: var(--primary-text-color, #1f2937);
    --echomap-wall-partition: var(--secondary-text-color, #6b7280);
    --echomap-accent: var(--primary-color, #03a9f4);
    --echomap-live: var(--success-color, #22c55e);
    --echomap-offline: var(--error-color, #ef4444);
  }
  ha-card {
    background: var(--card-background-color, #fff);
    color: var(--primary-text-color, #111827);
    overflow: hidden;
  }
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--divider-color, rgba(127, 127, 127, 0.25));
    flex-wrap: wrap;
  }
  .title-group {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }
  .title {
    font-size: 1.05rem;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .status-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.3));
  }
  .status-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--echomap-offline);
  }
  .status-pill.live .status-dot {
    background: var(--echomap-live);
  }
  .controls {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .presence-count {
    font-size: 0.85rem;
    color: var(--secondary-text-color, #6b7280);
    margin-right: 4px;
  }
  button {
    appearance: none;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.35));
    background: transparent;
    color: var(--primary-text-color, inherit);
    border-radius: 8px;
    padding: 5px 11px;
    font-size: 0.82rem;
    font-weight: 600;
    cursor: pointer;
  }
  button.primary {
    background: var(--echomap-accent);
    border-color: var(--echomap-accent);
    color: #fff;
  }
  button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .canvas-wrap {
    padding: 10px 14px 14px;
  }
  svg.map-svg {
    width: 100%;
    height: auto;
    max-height: 460px;
    display: block;
    touch-action: none;
    user-select: none;
    border-radius: 8px;
    background: rgba(127, 127, 127, 0.04);
  }
  .grid-line {
    stroke: var(--divider-color, rgba(127, 127, 127, 0.2));
    stroke-width: 0.02;
  }
  .room-poly {
    fill: rgba(127, 127, 127, 0.07);
    stroke: var(--divider-color, rgba(127, 127, 127, 0.4));
    stroke-width: 0.04;
    transition: fill 0.25s ease;
  }
  .room-poly.occupied {
    fill: color-mix(in srgb, var(--echomap-accent) 16%, transparent);
    stroke: var(--echomap-accent);
  }
  .room-label {
    fill: var(--secondary-text-color, #6b7280);
    font-size: 0.32px;
    font-weight: 600;
    text-anchor: middle;
    dominant-baseline: middle;
    pointer-events: none;
  }
  .wall-line.load_bearing {
    stroke: var(--echomap-wall-bearing);
    stroke-width: 0.16;
    stroke-linecap: round;
  }
  .wall-line.partition {
    stroke: var(--echomap-wall-partition);
    stroke-width: 0.09;
    stroke-dasharray: 0.22 0.14;
    stroke-linecap: round;
  }
  .node-dot {
    fill: var(--card-background-color, #fff);
    stroke: var(--primary-text-color, #374151);
    stroke-width: 0.05;
  }
  .node-label {
    fill: var(--secondary-text-color, #6b7280);
    font-size: 0.22px;
    text-anchor: middle;
    pointer-events: none;
  }
  .trail-seg {
    stroke: var(--echomap-accent);
    stroke-width: 0.07;
    stroke-linecap: round;
    fill: none;
  }
  .target-group {
    transition: transform 0.24s linear;
  }
  .target-halo {
    fill: color-mix(in srgb, var(--echomap-accent) 18%, transparent);
    stroke: var(--echomap-accent);
    stroke-width: 0.03;
    stroke-opacity: 0.55;
  }
  .target-dot.moving {
    fill: var(--echomap-accent);
    stroke: #fff;
    stroke-width: 0.04;
  }
  .target-dot.static {
    fill: var(--echomap-live);
    stroke: #fff;
    stroke-width: 0.04;
  }
  .target-pulse {
    fill: none;
    stroke: var(--echomap-accent);
    stroke-width: 0.04;
    opacity: 0.75;
    animation: echomap-pulse 1.6s ease-out infinite;
  }
  @keyframes echomap-pulse {
    0% {
      r: 0.18;
      opacity: 0.85;
    }
    100% {
      r: 0.52;
      opacity: 0;
    }
  }
  .target-label {
    fill: var(--primary-text-color, #111827);
    font-size: 0.24px;
    font-weight: 700;
    text-anchor: middle;
    pointer-events: none;
  }
  .edit-handle {
    fill: var(--echomap-accent);
    stroke: #fff;
    stroke-width: 0.04;
    cursor: grab;
  }
  .edit-handle:active {
    cursor: grabbing;
  }
  .notice {
    padding: 0 16px 10px;
    font-size: 0.8rem;
    color: var(--secondary-text-color, #6b7280);
  }
  .notice.error {
    color: var(--echomap-offline);
  }
`;

function _svgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

function _cloneList(list) {
  return Array.isArray(list) ? JSON.parse(JSON.stringify(list)) : [];
}

class EchoMapCard extends HTMLElement {
  constructor() {
    super();
    this._config = { title: "EchoMap Spatial Map" };
    this._hass = null;
    this._snapshot = null;
    this._connected = false;
    this._subscribed = false;
    this._destroyed = false;
    this._unsubPromise = null;

    this._editMode = false;
    this._saving = false;
    this._notice = "";
    this._noticeError = false;
    this._draftWalls = [];
    this._draftNodes = [];
    this._dragState = null;

    this._domBuilt = false;
    this._layers = {};
  }

  static getStubConfig() {
    return { title: "EchoMap Spatial Map" };
  }

  setConfig(config) {
    this._config = {
      title: "EchoMap Spatial Map",
      ...(config || {}),
    };
    if (this._domBuilt && this._titleEl) {
      this._titleEl.textContent = this._config.title;
    }
  }

  getCardSize() {
    return 5;
  }

  set hass(hass) {
    const prevHass = this._hass;
    this._hass = hass;
    if (!this._domBuilt) {
      this._buildDom();
    }
    if (hass && hass.connection && (!this._subscribed || prevHass !== hass)) {
      this._ensureSubscription();
    }
  }

  connectedCallback() {
    this._destroyed = false;
    if (!this._domBuilt) {
      this._buildDom();
    }
    if (this._hass && this._hass.connection && !this._subscribed) {
      this._ensureSubscription();
    }
  }

  disconnectedCallback() {
    this._destroyed = true;
    this._teardownSubscription();
  }

  _buildDom() {
    const root = this.shadowRoot || this.attachShadow({ mode: "open" });
    root.innerHTML = "";

    const style = document.createElement("style");
    style.textContent = CARD_STYLES;

    const card = document.createElement("ha-card");

    const header = document.createElement("div");
    header.className = "header";

    const titleGroup = document.createElement("div");
    titleGroup.className = "title-group";

    this._titleEl = document.createElement("span");
    this._titleEl.className = "title";
    this._titleEl.textContent = this._config.title || "EchoMap Spatial Map";

    this._statusPill = document.createElement("span");
    this._statusPill.className = "status-pill";
    const statusDot = document.createElement("span");
    statusDot.className = "status-dot";
    this._statusText = document.createElement("span");
    this._statusText.textContent = "Hors ligne";
    this._statusPill.append(statusDot, this._statusText);

    titleGroup.append(this._titleEl, this._statusPill);

    const controls = document.createElement("div");
    controls.className = "controls";

    this._presenceEl = document.createElement("span");
    this._presenceEl.className = "presence-count";
    this._presenceEl.textContent = "0 présence";

    this._editBtn = document.createElement("button");
    this._editBtn.type = "button";
    this._editBtn.textContent = "Éditer";
    this._editBtn.addEventListener("click", () => this._enterEditMode());

    this._saveBtn = document.createElement("button");
    this._saveBtn.type = "button";
    this._saveBtn.className = "primary";
    this._saveBtn.textContent = "Enregistrer";
    this._saveBtn.hidden = true;
    this._saveBtn.addEventListener("click", () => this._saveLayout());

    this._cancelBtn = document.createElement("button");
    this._cancelBtn.type = "button";
    this._cancelBtn.textContent = "Annuler";
    this._cancelBtn.hidden = true;
    this._cancelBtn.addEventListener("click", () => this._cancelEditMode());

    controls.append(
      this._presenceEl,
      this._editBtn,
      this._saveBtn,
      this._cancelBtn
    );
    header.append(titleGroup, controls);

    const canvasWrap = document.createElement("div");
    canvasWrap.className = "canvas-wrap";

    this._svg = _svgEl("svg", {
      class: "map-svg",
      viewBox: "-0.6 -0.6 12.7 9.4",
      preserveAspectRatio: "xMidYMid meet",
    });

    this._layers = {
      grid: _svgEl("g", { class: "layer-grid" }),
      rooms: _svgEl("g", { class: "layer-rooms" }),
      walls: _svgEl("g", { class: "layer-walls" }),
      nodes: _svgEl("g", { class: "layer-nodes" }),
      trails: _svgEl("g", { class: "layer-trails" }),
      targets: _svgEl("g", { class: "layer-targets" }),
      handles: _svgEl("g", { class: "layer-handles" }),
    };
    Object.values(this._layers).forEach((layer) => this._svg.appendChild(layer));

    this._svg.addEventListener("pointermove", (ev) => this._onPointerMove(ev));
    this._svg.addEventListener("pointerup", (ev) => this._onPointerUp(ev));
    this._svg.addEventListener("pointercancel", (ev) => this._onPointerUp(ev));

    canvasWrap.appendChild(this._svg);

    this._noticeEl = document.createElement("div");
    this._noticeEl.className = "notice";
    this._noticeEl.hidden = true;

    card.append(header, canvasWrap, this._noticeEl);
    root.append(style, card);
    this._domBuilt = true;
    this._render();
  }

  _ensureSubscription() {
    if (!this._hass || !this._hass.connection || this._subscribed) {
      return;
    }
    this._subscribed = true;
    try {
      const subPromise = this._hass.connection.subscribeMessage(
        (msg) => this._handleSnapshot(msg),
        { type: WS_SUBSCRIBE_TYPE }
      );
      this._unsubPromise = Promise.resolve(subPromise)
        .then((unsub) => {
          if (this._destroyed && typeof unsub === "function") {
            unsub();
            return null;
          }
          return unsub;
        })
        .catch(() => {
          this._connected = false;
          this._subscribed = false;
          this._renderHeader();
          return null;
        });
    } catch (_err) {
      this._connected = false;
      this._subscribed = false;
      this._renderHeader();
    }
  }

  _teardownSubscription() {
    this._subscribed = false;
    this._connected = false;
    const promise = this._unsubPromise;
    this._unsubPromise = null;
    if (promise) {
      promise.then((unsub) => {
        if (typeof unsub === "function") {
          unsub();
        }
      });
    }
  }

  _handleSnapshot(payload) {
    const snap =
      payload && payload.event && typeof payload.event === "object"
        ? payload.event
        : payload;
    if (!snap || typeof snap !== "object") {
      return;
    }
    this._snapshot = snap;
    this._connected = true;
    this._render();
  }

  _enterEditMode() {
    const snap = this._snapshot || {};
    this._draftWalls = _cloneList(snap.inferred_walls);
    this._draftNodes = _cloneList(snap.nodes);
    this._editMode = true;
    this._notice = "Glissez les points des murs ou des capteurs puis enregistrez.";
    this._noticeError = false;
    this._render();
  }

  _cancelEditMode() {
    this._editMode = false;
    this._dragState = null;
    this._draftWalls = [];
    this._draftNodes = [];
    this._notice = "";
    this._noticeError = false;
    this._render();
  }

  async _saveLayout() {
    if (!this._hass || typeof this._hass.callWS !== "function") {
      this._notice = "Connexion Home Assistant indisponible.";
      this._noticeError = true;
      this._renderHeader();
      return;
    }

    this._saving = true;
    this._renderHeader();
    try {
      await this._hass.callWS({
        type: WS_SAVE_LAYOUT_TYPE,
        inferred_walls: _cloneList(this._draftWalls),
        nodes: _cloneList(this._draftNodes),
      });
      if (this._snapshot) {
        this._snapshot = {
          ...this._snapshot,
          inferred_walls: _cloneList(this._draftWalls),
          nodes: _cloneList(this._draftNodes),
        };
      }
      this._editMode = false;
      this._dragState = null;
      this._notice = "Plan enregistré.";
      this._noticeError = false;
    } catch (err) {
      this._notice = `Erreur d'enregistrement : ${err?.message || "accès refusé"}`;
      this._noticeError = true;
    } finally {
      this._saving = false;
      this._render();
    }
  }

  _clientToMeters(clientX, clientY) {
    if (!this._svg || typeof this._svg.getScreenCTM !== "function") {
      return null;
    }
    const ctm = this._svg.getScreenCTM();
    if (!ctm) {
      return null;
    }
    const inv = ctm.inverse();
    let pt;
    if (typeof this._svg.createSVGPoint === "function") {
      const svgPt = this._svg.createSVGPoint();
      svgPt.x = clientX;
      svgPt.y = clientY;
      pt = svgPt.matrixTransform(inv);
    } else if (typeof DOMPoint === "function") {
      pt = new DOMPoint(clientX, clientY).matrixTransform(inv);
    } else {
      return null;
    }

    const bounds = (this._snapshot && this._snapshot.bounds) || {};
    const maxW = Math.max(1, Number(bounds.width_m) || 12);
    const maxH = Math.max(1, Number(bounds.height_m) || 8);
    const x = Math.round(Math.min(maxW, Math.max(0, pt.x)) * 100) / 100;
    const y = Math.round(Math.min(maxH, Math.max(0, pt.y)) * 100) / 100;
    return [x, y];
  }

  _onPointerMove(ev) {
    if (!this._editMode || !this._dragState) {
      return;
    }
    const coords = this._clientToMeters(ev.clientX, ev.clientY);
    if (!coords) {
      return;
    }
    const { kind, index, endpoint } = this._dragState;
    if (kind === "node" && this._draftNodes[index]) {
      this._draftNodes[index].x = coords[0];
      this._draftNodes[index].y = coords[1];
    } else if (kind === "wall" && this._draftWalls[index]) {
      this._draftWalls[index][endpoint] = coords;
    }
    this._renderWallsAndNodes();
    this._renderEditHandles();
  }

  _onPointerUp(ev) {
    if (!this._dragState) {
      return;
    }
    if (
      this._svg &&
      typeof this._svg.releasePointerCapture === "function" &&
      ev.pointerId !== undefined
    ) {
      try {
        this._svg.releasePointerCapture(ev.pointerId);
      } catch (_err) {
        // Ignore if capture was not held.
      }
    }
    this._dragState = null;
  }

  _render() {
    if (!this._domBuilt) {
      return;
    }
    this._renderHeader();

    const snap = this._snapshot || {
      bounds: { width_m: 11.5, height_m: 8.2 },
      rooms: [],
      inferred_walls: [],
      nodes: [],
      targets: [],
    };
    const bounds = snap.bounds || { width_m: 11.5, height_m: 8.2 };
    const widthM = Math.max(1, Number(bounds.width_m) || 11.5);
    const heightM = Math.max(1, Number(bounds.height_m) || 8.2);
    const pad = 0.6;
    this._svg.setAttribute(
      "viewBox",
      `${-pad} ${-pad} ${widthM + 2 * pad} ${heightM + 2 * pad}`
    );

    this._renderGrid(widthM, heightM);
    this._renderRooms(snap.rooms || [], snap.targets || []);
    this._renderWallsAndNodes();
    this._renderTargets(snap.targets || []);
    this._renderEditHandles();
  }

  _renderHeader() {
    this._statusPill.classList.toggle("live", this._connected);
    this._statusText.textContent = this._connected ? "Live" : "Hors ligne";

    const targets = (this._snapshot && this._snapshot.targets) || [];
    const count = targets.length;
    this._presenceEl.textContent =
      count <= 1 ? `${count} présence` : `${count} présences`;

    this._editBtn.hidden = this._editMode;
    this._saveBtn.hidden = !this._editMode;
    this._cancelBtn.hidden = !this._editMode;
    this._saveBtn.disabled = this._saving;
    this._cancelBtn.disabled = this._saving;

    if (this._notice) {
      this._noticeEl.textContent = this._notice;
      this._noticeEl.classList.toggle("error", this._noticeError);
      this._noticeEl.hidden = false;
    } else {
      this._noticeEl.hidden = true;
    }
  }

  _renderGrid(widthM, heightM) {
    const grid = this._layers.grid;
    grid.replaceChildren();
    const maxX = Math.ceil(widthM);
    const maxY = Math.ceil(heightM);
    for (let x = 0; x <= maxX; x += 1) {
      grid.appendChild(
        _svgEl("line", { x1: x, y1: 0, x2: x, y2: heightM, class: "grid-line" })
      );
    }
    for (let y = 0; y <= maxY; y += 1) {
      grid.appendChild(
        _svgEl("line", { x1: 0, y1: y, x2: widthM, y2: y, class: "grid-line" })
      );
    }
  }

  _renderRooms(rooms, targets) {
    const layer = this._layers.rooms;
    layer.replaceChildren();
    const occupiedAreas = new Set(
      targets.map((t) => t.area_id).filter((id) => Boolean(id))
    );

    for (const room of rooms) {
      const poly = Array.isArray(room.polygon) ? room.polygon : [];
      if (poly.length < 3) {
        continue;
      }
      const pointsAttr = poly.map((p) => `${p[0]},${p[1]}`).join(" ");
      const isOccupied = occupiedAreas.has(room.area_id);
      layer.appendChild(
        _svgEl("polygon", {
          points: pointsAttr,
          class: `room-poly${isOccupied ? " occupied" : ""}`,
        })
      );

      let sumX = 0;
      let sumY = 0;
      const count =
        poly.length > 3 &&
        poly[0][0] === poly[poly.length - 1][0] &&
        poly[0][1] === poly[poly.length - 1][1]
          ? poly.length - 1
          : poly.length;
      for (let i = 0; i < count; i += 1) {
        sumX += Number(poly[i][0]) || 0;
        sumY += Number(poly[i][1]) || 0;
      }
      const label = _svgEl("text", {
        x: (sumX / count).toFixed(2),
        y: (sumY / count).toFixed(2),
        class: "room-label",
      });
      label.textContent = room.name || room.area_id || "";
      layer.appendChild(label);
    }
  }

  _renderWallsAndNodes() {
    const snap = this._snapshot || {};
    const walls = this._editMode ? this._draftWalls : snap.inferred_walls || [];
    const nodes = this._editMode ? this._draftNodes : snap.nodes || [];

    const wallLayer = this._layers.walls;
    wallLayer.replaceChildren();
    for (const wall of walls) {
      if (!Array.isArray(wall.from) || !Array.isArray(wall.to)) {
        continue;
      }
      const wallType =
        wall.type === "load_bearing" ? "load_bearing" : "partition";
      wallLayer.appendChild(
        _svgEl("line", {
          x1: wall.from[0],
          y1: wall.from[1],
          x2: wall.to[0],
          y2: wall.to[1],
          class: `wall-line ${wallType}`,
        })
      );
    }

    const nodeLayer = this._layers.nodes;
    nodeLayer.replaceChildren();
    for (const node of nodes) {
      if (node.x === undefined || node.y === undefined) {
        continue;
      }
      nodeLayer.appendChild(
        _svgEl("circle", {
          cx: node.x,
          cy: node.y,
          r: 0.12,
          class: "node-dot",
        })
      );
      const label = _svgEl("text", {
        x: node.x,
        y: Number(node.y) - 0.2,
        class: "node-label",
      });
      label.textContent = node.id || "";
      nodeLayer.appendChild(label);
    }
  }

  _renderTargets(targets) {
    const trailsLayer = this._layers.trails;
    trailsLayer.replaceChildren();
    const targetsLayer = this._layers.targets;

    const existingGroups = new Map();
    for (const child of targetsLayer.children) {
      const tid = child.getAttribute("data-target-id");
      if (tid) {
        existingGroups.set(tid, child);
      }
    }

    const activeIds = new Set();
    for (const target of targets) {
      const tid = String(target.id || "");
      if (!tid) {
        continue;
      }
      activeIds.add(tid);

      const trail = Array.isArray(target.trail) ? target.trail : [];
      for (let i = 1; i < trail.length; i += 1) {
        const p0 = trail[i - 1];
        const p1 = trail[i];
        const opacity = ((i / Math.max(1, trail.length - 1)) * 0.75).toFixed(2);
        trailsLayer.appendChild(
          _svgEl("line", {
            x1: p0[0],
            y1: p0[1],
            x2: p1[0],
            y2: p1[1],
            class: "trail-seg",
            "stroke-opacity": opacity,
          })
        );
      }

      let group = existingGroups.get(tid);
      if (!group) {
        group = _svgEl("g", {
          class: "target-group",
          "data-target-id": tid,
        });
        const halo = _svgEl("circle", { cx: 0, cy: 0, class: "target-halo" });
        const pulse = _svgEl("circle", {
          cx: 0,
          cy: 0,
          r: 0.18,
          class: "target-pulse",
        });
        const dot = _svgEl("circle", {
          cx: 0,
          cy: 0,
          r: 0.16,
          class: "target-dot",
        });
        const label = _svgEl("text", { x: 0, y: -0.28, class: "target-label" });
        label.textContent = tid;
        group.append(halo, pulse, dot, label);
        targetsLayer.appendChild(group);
      }

      const x = Number(target.x) || 0;
      const y = Number(target.y) || 0;
      const accuracy = Math.max(0.2, Number(target.accuracy_m) || 0.6);
      const state = target.state === "static" ? "static" : "moving";

      group.style.transform = `translate(${x}px, ${y}px)`;
      const [halo, pulse, dot] = group.children;
      halo.setAttribute("r", String(accuracy));
      pulse.style.display = state === "moving" ? "" : "none";
      dot.setAttribute("class", `target-dot ${state}`);
    }

    for (const [tid, group] of existingGroups.entries()) {
      if (!activeIds.has(tid)) {
        group.remove();
      }
    }
  }

  _renderEditHandles() {
    const layer = this._layers.handles;
    layer.replaceChildren();
    if (!this._editMode) {
      return;
    }

    const bindDrag = (el, state) => {
      el.addEventListener("pointerdown", (ev) => {
        ev.stopPropagation();
        this._dragState = state;
        if (
          this._svg &&
          typeof this._svg.setPointerCapture === "function" &&
          ev.pointerId !== undefined
        ) {
          try {
            this._svg.setPointerCapture(ev.pointerId);
          } catch (_err) {
            // Ignore in synthetic environments.
          }
        }
      });
    };

    this._draftNodes.forEach((node, index) => {
      if (node.x === undefined || node.y === undefined) {
        return;
      }
      const handle = _svgEl("circle", {
        cx: node.x,
        cy: node.y,
        r: 0.2,
        class: "edit-handle",
      });
      bindDrag(handle, { kind: "node", index });
      layer.appendChild(handle);
    });

    this._draftWalls.forEach((wall, index) => {
      for (const endpoint of ["from", "to"]) {
        if (!Array.isArray(wall[endpoint])) {
          continue;
        }
        const handle = _svgEl("circle", {
          cx: wall[endpoint][0],
          cy: wall[endpoint][1],
          r: 0.18,
          class: "edit-handle",
        });
        bindDrag(handle, { kind: "wall", index, endpoint });
        layer.appendChild(handle);
      }
    });
  }
}

if (!customElements.get("echomap-card")) {
  customElements.define("echomap-card", EchoMapCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card && card.type === "echomap-card")) {
  window.customCards.push({
    type: "echomap-card",
    name: "EchoMap Spatial Radio Map",
    description:
      "Carte vectorielle temps réel des pièces, murs inférés et occupants.",
    preview: true,
  });
}

/**
 * EchoMap Interactive Lovelace Card (Multi-floor 2D / 3D Isometric & Visual Editor).
 * Native ES Web Component without external dependencies or build step.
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
    --echomap-warn: var(--warning-color, #f59e0b);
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
    gap: 8px;
    min-width: 0;
    flex-wrap: wrap;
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
  .unassigned-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.76rem;
    font-weight: 600;
    border: 1px solid var(--echomap-warn);
    color: var(--echomap-warn);
    background: rgba(245, 158, 11, 0.12);
    cursor: pointer;
  }
  .controls {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .presence-count {
    font-size: 0.85rem;
    color: var(--secondary-text-color, #6b7280);
    margin-right: 2px;
  }
  .view-toggle {
    display: inline-flex;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.35));
    border-radius: 8px;
    overflow: hidden;
  }
  .view-toggle button {
    border: none;
    border-radius: 0;
    padding: 5px 9px;
    font-size: 0.78rem;
  }
  .view-toggle button.active {
    background: var(--echomap-accent);
    color: #fff;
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
  button.danger {
    border-color: var(--echomap-offline);
    color: var(--echomap-offline);
  }
  button.compact {
    padding: 3px 8px;
    font-size: 0.76rem;
  }
  button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .floor-bar {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 8px 16px;
    border-bottom: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    overflow-x: auto;
    scrollbar-width: none;
  }
  .floor-bar[hidden] {
    display: none;
  }
  .floor-tab {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 600;
    white-space: nowrap;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.3));
    background: transparent;
  }
  .floor-tab.active {
    background: var(--echomap-accent);
    border-color: var(--echomap-accent);
    color: #fff;
  }
  .floor-count {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 18px;
    height: 18px;
    padding: 0 5px;
    border-radius: 999px;
    font-size: 0.72rem;
    background: rgba(127, 127, 127, 0.18);
  }
  .floor-tab.active .floor-count {
    background: rgba(255, 255, 255, 0.25);
    color: #fff;
  }
  .floor-tab:not(.active) .floor-count.has-targets {
    background: rgba(3, 169, 244, 0.16);
    color: var(--echomap-accent);
  }
  .residents-bar {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 6px 16px;
    border-bottom: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    flex-wrap: wrap;
  }
  .residents-bar[hidden] {
    display: none;
  }
  .resident-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.76rem;
    font-weight: 600;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.3));
    color: var(--secondary-text-color, #6b7280);
  }
  .resident-pill.home {
    border-color: var(--echomap-live);
    color: var(--primary-text-color, #111827);
    background: rgba(34, 197, 94, 0.1);
  }
  .resident-pill.not_home {
    opacity: 0.72;
  }
  .resident-pill.unknown {
    opacity: 0.6;
    border-style: dashed;
  }
  .resident-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--secondary-text-color, #9ca3af);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 0.65rem;
    font-weight: 700;
  }
  .resident-pill.home .resident-dot {
    background: var(--echomap-live);
  }
  .resident-pill.unknown .resident-dot {
    background: transparent;
    width: auto;
    height: auto;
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
  svg.map-svg[hidden] {
    display: none;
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
  .room-poly.editable {
    cursor: grab;
  }
  .room-poly.editable:active {
    cursor: grabbing;
  }
  .room-poly.selected {
    stroke: var(--echomap-accent);
    stroke-width: 0.08;
    stroke-dasharray: 0.16 0.08;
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
  .stair-radius {
    fill: rgba(3, 169, 244, 0.08);
    stroke: var(--echomap-accent);
    stroke-width: 0.03;
    stroke-dasharray: 0.14 0.1;
  }
  .stair-badge {
    fill: var(--card-background-color, #fff);
    stroke: var(--echomap-accent);
    stroke-width: 0.05;
    cursor: pointer;
  }
  .stair-badge.selected {
    stroke: var(--echomap-warn);
    stroke-width: 0.08;
  }
  .stair-steps {
    fill: none;
    stroke: var(--echomap-accent);
    stroke-width: 0.04;
    stroke-linecap: round;
    stroke-linejoin: round;
    pointer-events: none;
  }
  .stair-label {
    fill: var(--echomap-accent);
    font-size: 0.21px;
    font-weight: 700;
    text-anchor: middle;
    pointer-events: none;
  }
  .node-dot {
    fill: var(--card-background-color, #fff);
    stroke: var(--primary-text-color, #374151);
    stroke-width: 0.05;
    cursor: pointer;
  }
  .node-dot.unassigned {
    stroke: var(--echomap-warn);
    stroke-dasharray: 0.08 0.05;
    fill: rgba(245, 158, 11, 0.18);
  }
  .node-dot.selected {
    stroke: var(--echomap-accent);
    stroke-width: 0.09;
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
  .detection-link {
    stroke: var(--echomap-accent);
    stroke-width: 0.04;
    stroke-dasharray: 0.14 0.1;
    stroke-opacity: 0.5;
    fill: none;
    pointer-events: none;
  }
  .detection-link.primary {
    stroke-width: 0.055;
    stroke-opacity: 0.78;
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
  .target-sensors-label {
    fill: var(--secondary-text-color, #6b7280);
    font-size: 0.17px;
    font-weight: 500;
    text-anchor: middle;
    pointer-events: none;
  }
  .edit-handle {
    fill: var(--echomap-accent);
    stroke: #fff;
    stroke-width: 0.04;
    cursor: grab;
  }
  .edit-handle.stair-handle {
    fill: var(--echomap-warn);
  }
  .edit-handle.room-resize-handle {
    fill: #fff;
    stroke: var(--echomap-accent);
    stroke-width: 0.05;
    cursor: nwse-resize;
  }
  .edit-handle.selected {
    stroke: var(--echomap-warn);
    stroke-width: 0.06;
  }
  .edit-handle:active {
    cursor: grabbing;
  }

  /* 3D Isometric Stacked View */
  .iso-wrap {
    width: 100%;
    overflow: hidden;
    border-radius: 8px;
    background: rgba(127, 127, 127, 0.04);
  }
  .iso-wrap[hidden] {
    display: none;
  }
  .iso-stage {
    position: relative;
    width: 100%;
    height: 360px;
    display: flex;
    align-items: center;
    justify-content: center;
    perspective: 1200px;
    overflow: hidden;
  }
  .iso-stack {
    position: relative;
    width: 68%;
    max-width: 420px;
    transform-style: preserve-3d;
    transform: rotateX(55deg) rotateZ(-28deg);
    transition: transform 0.25s ease;
  }
  .iso-floor-layer {
    position: absolute;
    inset: 0;
    border-radius: 8px;
    border: 1.5px solid var(--divider-color, rgba(127, 127, 127, 0.45));
    background: rgba(127, 127, 127, 0.08);
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.08);
    cursor: pointer;
    transform-style: preserve-3d;
    transition: border-color 0.2s ease, background 0.2s ease;
  }
  .iso-floor-layer.selected {
    border-color: var(--echomap-accent);
    background: rgba(3, 169, 244, 0.07);
    box-shadow: 0 0 0 2px rgba(3, 169, 244, 0.25);
  }
  .iso-floor-svg {
    width: 100%;
    height: 100%;
    display: block;
    overflow: visible;
    pointer-events: none;
  }
  .iso-floor-layer .room-poly {
    fill: rgba(127, 127, 127, 0.12);
    fill-opacity: 0.72;
  }
  .iso-floor-layer .room-poly.occupied {
    fill: color-mix(in srgb, var(--echomap-accent) 24%, transparent);
    fill-opacity: 0.85;
  }
  .iso-floor-label {
    position: absolute;
    left: calc(100% + 10px);
    top: 50%;
    transform: translateY(-50%) rotateZ(28deg) rotateX(-35deg);
    transform-origin: left center;
    padding: 2px 8px;
    border-radius: 6px;
    background: var(--card-background-color, #fff);
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.35));
    color: var(--primary-text-color, #111827);
    font-size: 0.72rem;
    font-weight: 700;
    white-space: nowrap;
    pointer-events: none;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.1);
  }
  .iso-floor-layer.selected .iso-floor-label {
    border-color: var(--echomap-accent);
    color: var(--echomap-accent);
  }
  .iso-stair-connector {
    position: absolute;
    width: 2px;
    margin-left: -1px;
    border-left: 2px dashed var(--echomap-accent);
    background: linear-gradient(
      to bottom,
      rgba(3, 169, 244, 0.65),
      rgba(3, 169, 244, 0.2)
    );
    transform-origin: 50% 0%;
    pointer-events: none;
    opacity: 0.85;
  }
  .iso-hint {
    text-align: center;
    font-size: 0.74rem;
    color: var(--secondary-text-color, #6b7280);
    padding: 0 10px 8px;
  }

  /* Compact Edit Panel */
  .edit-panel {
    margin: 0 14px 12px;
    padding: 10px 12px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.28));
    border-radius: 10px;
    background: rgba(127, 127, 127, 0.04);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .edit-panel[hidden] {
    display: none;
  }
  .edit-section {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .edit-section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .edit-section-title {
    font-size: 0.78rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    color: var(--secondary-text-color, #6b7280);
  }
  .edit-section-title.warn {
    color: var(--echomap-warn);
  }
  .edit-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding: 5px 8px;
    border-radius: 7px;
    background: var(--card-background-color, #fff);
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.22));
    font-size: 0.8rem;
  }
  .edit-row.selected {
    border-color: var(--echomap-accent);
  }
  .edit-row-label {
    font-weight: 600;
    min-width: 90px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .edit-row-controls {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  select.floor-select {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.35));
    background: var(--card-background-color, #fff);
    color: var(--primary-text-color, inherit);
    border-radius: 6px;
    padding: 3px 7px;
    font-size: 0.78rem;
  }
  .edit-empty {
    font-size: 0.78rem;
    color: var(--secondary-text-color, #6b7280);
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

function _cloneMap(obj) {
  return obj && typeof obj === "object" && !Array.isArray(obj)
    ? JSON.parse(JSON.stringify(obj))
    : {};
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

    this._viewMode = "2d";
    this._selectedFloorId = null;

    this._editMode = false;
    this._saving = false;
    this._notice = "";
    this._noticeError = false;
    this._draftWalls = [];
    this._draftNodes = [];
    this._draftRooms = [];
    this._draftFloors = [];
    this._draftStairs = [];
    this._draftNodeFloorOverrides = {};
    this._selectedNodeId = null;
    this._selectedRoomId = null;
    this._selectedStairIndex = null;
    this._dragState = null;

    this._domBuilt = false;
    this._layers = {};
    this._isoSignature = "";
    this._isoLayersByFloor = new Map();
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

    this._unassignedBtn = document.createElement("button");
    this._unassignedBtn.type = "button";
    this._unassignedBtn.className = "unassigned-pill";
    this._unassignedBtn.hidden = true;
    this._unassignedBtn.addEventListener("click", () => this._enterEditMode());

    titleGroup.append(this._titleEl, this._statusPill, this._unassignedBtn);

    const controls = document.createElement("div");
    controls.className = "controls";

    this._presenceEl = document.createElement("span");
    this._presenceEl.className = "presence-count";
    this._presenceEl.textContent = "0 présence";

    this._viewToggleWrap = document.createElement("div");
    this._viewToggleWrap.className = "view-toggle";
    this._viewToggleWrap.hidden = true;

    this._btn2d = document.createElement("button");
    this._btn2d.type = "button";
    this._btn2d.textContent = "2D";
    this._btn2d.addEventListener("click", () => this._setViewMode("2d"));

    this._btn3d = document.createElement("button");
    this._btn3d.type = "button";
    this._btn3d.textContent = "3D";
    this._btn3d.addEventListener("click", () => this._setViewMode("3d"));

    this._viewToggleWrap.append(this._btn2d, this._btn3d);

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
      this._viewToggleWrap,
      this._editBtn,
      this._saveBtn,
      this._cancelBtn
    );
    header.append(titleGroup, controls);

    this._residentsBarEl = document.createElement("div");
    this._residentsBarEl.className = "residents-bar";
    this._residentsBarEl.hidden = true;

    this._floorBarEl = document.createElement("div");
    this._floorBarEl.className = "floor-bar";
    this._floorBarEl.hidden = true;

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
      stairs: _svgEl("g", { class: "layer-stairs" }),
      detections: _svgEl("g", { class: "layer-detections" }),
      nodes: _svgEl("g", { class: "layer-nodes" }),
      trails: _svgEl("g", { class: "layer-trails" }),
      targets: _svgEl("g", { class: "layer-targets" }),
      handles: _svgEl("g", { class: "layer-handles" }),
    };
    Object.values(this._layers).forEach((layer) => this._svg.appendChild(layer));

    this._svg.addEventListener("pointermove", (ev) => this._onPointerMove(ev));
    this._svg.addEventListener("pointerup", (ev) => this._onPointerUp(ev));
    this._svg.addEventListener("pointercancel", (ev) => this._onPointerUp(ev));

    this._isoWrap = document.createElement("div");
    this._isoWrap.className = "iso-wrap";
    this._isoWrap.hidden = true;

    this._isoStage = document.createElement("div");
    this._isoStage.className = "iso-stage";
    this._isoStack = document.createElement("div");
    this._isoStack.className = "iso-stack";
    this._isoStage.appendChild(this._isoStack);

    const isoHint = document.createElement("div");
    isoHint.className = "iso-hint";
    isoHint.textContent = "Touchez ou cliquez un étage pour le sélectionner.";

    this._isoWrap.append(this._isoStage, isoHint);

    canvasWrap.append(this._svg, this._isoWrap);

    this._editPanelEl = document.createElement("div");
    this._editPanelEl.className = "edit-panel";
    this._editPanelEl.hidden = true;

    this._noticeEl = document.createElement("div");
    this._noticeEl.className = "notice";
    this._noticeEl.hidden = true;

    card.append(
      header,
      this._residentsBarEl,
      this._floorBarEl,
      canvasWrap,
      this._editPanelEl,
      this._noticeEl
    );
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
    this._syncSelectedFloor();
    this._render();
  }

  _getSortedFloors(sourceFloors) {
    const snap = this._snapshot || {};
    const raw =
      sourceFloors !== undefined
        ? sourceFloors
        : this._editMode
          ? this._draftFloors
          : snap.floors;
    if (!Array.isArray(raw) || raw.length === 0) {
      return [];
    }
    const items = raw
      .filter((f) => f && typeof f === "object" && f.floor_id)
      .map((f) => ({
        floor_id: String(f.floor_id),
        name: String(f.name || f.floor_id),
        level: Number(f.level) || 0,
        elevation_m:
          f.elevation_m !== undefined && f.elevation_m !== null
            ? Number(f.elevation_m) || 0
            : (Number(f.level) || 0) * 2.7,
      }));
    items.sort((a, b) => {
      if (a.level !== b.level) {
        return a.level - b.level;
      }
      if (a.elevation_m !== b.elevation_m) {
        return a.elevation_m - b.elevation_m;
      }
      return a.floor_id.localeCompare(b.floor_id);
    });
    return items;
  }

  _isMultiFloor() {
    return this._getSortedFloors().length > 0;
  }

  _getDefaultFloorId(sortedFloors) {
    const floors = sortedFloors || this._getSortedFloors();
    if (!floors.length) {
      return null;
    }
    const ground = floors.find((f) => Number(f.level) === 0);
    return ground ? ground.floor_id : floors[0].floor_id;
  }

  _syncSelectedFloor() {
    const floors = this._getSortedFloors();
    if (!floors.length) {
      this._selectedFloorId = null;
      if (this._viewMode === "3d") {
        this._viewMode = "2d";
      }
      return;
    }
    const exists = floors.some((f) => f.floor_id === this._selectedFloorId);
    if (!exists) {
      this._selectedFloorId = this._getDefaultFloorId(floors);
    }
  }

  _selectFloor(floorId) {
    this._selectedFloorId = floorId;
    this._render();
  }

  _setViewMode(mode) {
    if (mode === "3d" && (this._editMode || !this._isMultiFloor())) {
      return;
    }
    this._viewMode = mode === "3d" ? "3d" : "2d";
    this._render();
  }

  _getUnassignedNodeIds() {
    const snap = this._snapshot || {};
    if (this._editMode) {
      const seen = new Set();
      const unassigned = [];
      for (const node of this._draftNodes) {
        const nid = node && node.id ? String(node.id) : "";
        if (!nid) {
          continue;
        }
        seen.add(nid);
        if (!node.floor_id) {
          unassigned.push(nid);
        }
      }
      if (Array.isArray(snap.unassigned_nodes)) {
        for (const rawId of snap.unassigned_nodes) {
          const nid = String(rawId || "");
          if (nid && !seen.has(nid) && !this._draftNodeFloorOverrides[nid]) {
            unassigned.push(nid);
            seen.add(nid);
          }
        }
      }
      unassigned.sort();
      return unassigned;
    }

    if (Array.isArray(snap.unassigned_nodes)) {
      return snap.unassigned_nodes.map((id) => String(id)).filter(Boolean);
    }
    if (!this._isMultiFloor() || !Array.isArray(snap.nodes)) {
      return [];
    }
    return snap.nodes
      .filter((n) => n && n.id && !n.floor_id)
      .map((n) => String(n.id));
  }

  _computePolygonBBox(poly) {
    if (!Array.isArray(poly) || poly.length < 3) {
      return null;
    }
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const pt of poly) {
      if (!Array.isArray(pt) || pt.length < 2) {
        continue;
      }
      const px = Number(pt[0]);
      const py = Number(pt[1]);
      if (!Number.isFinite(px) || !Number.isFinite(py)) {
        continue;
      }
      if (px < minX) minX = px;
      if (py < minY) minY = py;
      if (px > maxX) maxX = px;
      if (py > maxY) maxY = py;
    }
    if (!Number.isFinite(minX) || !Number.isFinite(minY)) {
      return null;
    }
    return {
      x: Math.round(minX * 1000) / 1000,
      y: Math.round(minY * 1000) / 1000,
      width_m: Math.round(Math.max(0.1, maxX - minX) * 1000) / 1000,
      height_m: Math.round(Math.max(0.1, maxY - minY) * 1000) / 1000,
    };
  }

  _normalizeDraftRoom(rawRoom) {
    const room = _cloneMap(rawRoom);
    let poly = Array.isArray(room.polygon) ? _cloneList(room.polygon) : [];
    if (poly.length < 3) {
      const rx = Number(room.x) || 0.6;
      const ry = Number(room.y) || 0.6;
      const rw = Math.max(0.5, Number(room.width_m) || 4.0);
      const rh = Math.max(0.5, Number(room.height_m) || 3.5);
      poly = [
        [rx, ry],
        [rx + rw, ry],
        [rx + rw, ry + rh],
        [rx, ry + rh],
        [rx, ry],
      ];
    }
    const bbox = this._computePolygonBBox(poly) || {
      x: 0.6,
      y: 0.6,
      width_m: 4.0,
      height_m: 3.5,
    };
    room.polygon = poly;
    room.x = bbox.x;
    room.y = bbox.y;
    room.width_m = bbox.width_m;
    room.height_m = bbox.height_m;
    return room;
  }

  _computeDraftBounds() {
    const base = (this._snapshot && this._snapshot.bounds) || {};
    let maxW = Number(base.width_m) || 0;
    let maxH = Number(base.height_m) || 0;
    for (const room of this._draftRooms) {
      const bbox = this._computePolygonBBox(room && room.polygon);
      if (bbox) {
        maxW = Math.max(maxW, bbox.x + bbox.width_m + 0.6);
        maxH = Math.max(maxH, bbox.y + bbox.height_m + 0.6);
      }
    }
    for (const node of this._draftNodes) {
      if (node && node.x !== undefined && node.y !== undefined) {
        maxW = Math.max(maxW, (Number(node.x) || 0) + 0.6);
        maxH = Math.max(maxH, (Number(node.y) || 0) + 0.6);
      }
    }
    return {
      width_m: Math.round(Math.max(1, maxW || 11.5) * 1000) / 1000,
      height_m: Math.round(Math.max(1, maxH || 8.2) * 1000) / 1000,
    };
  }

  _setRoomFloor(areaId, floorId) {
    if (!this._editMode || !areaId) {
      return;
    }
    const cleanFloor = floorId ? String(floorId).trim() : null;
    const floors = this._getSortedFloors(this._draftFloors);
    const floorObj = cleanFloor
      ? floors.find((f) => f.floor_id === cleanFloor) || null
      : null;
    const elev = floorObj ? floorObj.elevation_m : 0.0;
    const room = this._draftRooms.find(
      (r) => r && String(r.area_id) === String(areaId)
    );
    if (!room) {
      return;
    }
    room.floor_id = cleanFloor;
    room.z = elev;
    this._render();
  }

  _enterEditMode() {
    const snap = this._snapshot || {};
    this._draftWalls = _cloneList(snap.inferred_walls);
    this._draftNodes = _cloneList(snap.nodes);
    const rawRooms = _cloneList(snap.rooms);
    const seenAreaIds = new Set(
      rawRooms.map((r) => (r && r.area_id ? String(r.area_id) : "")).filter(Boolean)
    );
    if (snap.room_layouts && typeof snap.room_layouts === "object") {
      for (const [aid, layout] of Object.entries(snap.room_layouts)) {
        if (aid && !seenAreaIds.has(aid) && layout && typeof layout === "object") {
          rawRooms.push({ area_id: aid, ..._cloneMap(layout) });
          seenAreaIds.add(aid);
        }
      }
    }
    this._draftRooms = rawRooms.map((r) => this._normalizeDraftRoom(r));
    this._draftFloors = _cloneList(snap.floors);
    this._draftStairs = _cloneList(snap.stairs);
    this._draftNodeFloorOverrides = _cloneMap(snap.node_floor_overrides);
    this._selectedNodeId = null;
    this._selectedRoomId = null;
    this._selectedStairIndex = null;
    this._viewMode = "2d";
    this._editMode = true;
    this._syncSelectedFloor();
    this._notice =
      "Glissez les pièces, poignées de taille, prises, murs et escaliers, ou réaffectez les étages ci-dessous.";
    this._noticeError = false;
    this._render();
  }

  _cancelEditMode() {
    this._editMode = false;
    this._dragState = null;
    this._draftWalls = [];
    this._draftNodes = [];
    this._draftRooms = [];
    this._draftFloors = [];
    this._draftStairs = [];
    this._draftNodeFloorOverrides = {};
    this._selectedNodeId = null;
    this._selectedRoomId = null;
    this._selectedStairIndex = null;
    this._notice = "";
    this._noticeError = false;
    this._syncSelectedFloor();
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
      const roomLayouts = {};
      for (const room of this._draftRooms) {
        const aid = room && room.area_id ? String(room.area_id).trim() : "";
        if (!aid) {
          continue;
        }
        const norm = this._normalizeDraftRoom(room);
        roomLayouts[aid] = {
          name: String(norm.name || aid),
          floor_id: norm.floor_id ? String(norm.floor_id) : null,
          polygon: _cloneList(norm.polygon),
          x: norm.x,
          y: norm.y,
          width_m: norm.width_m,
          height_m: norm.height_m,
        };
      }

      const nodePositions = {};
      for (const node of this._draftNodes) {
        const nid = node && node.id ? String(node.id).trim() : "";
        if (!nid || node.x === undefined || node.y === undefined) {
          continue;
        }
        const nx = Number(node.x);
        const ny = Number(node.y);
        if (Number.isFinite(nx) && Number.isFinite(ny)) {
          nodePositions[nid] = {
            x: Math.round(nx * 1000) / 1000,
            y: Math.round(ny * 1000) / 1000,
          };
        }
      }

      const payload = {
        type: WS_SAVE_LAYOUT_TYPE,
        room_layouts: roomLayouts,
        node_positions: nodePositions,
        node_floor_overrides: _cloneMap(this._draftNodeFloorOverrides),
        inferred_walls: _cloneList(this._draftWalls),
        stairs: _cloneList(this._draftStairs),
        floors: _cloneList(this._draftFloors),
      };
      await this._hass.callWS(payload);

      if (this._snapshot) {
        const nextRooms = _cloneList(this._draftRooms);
        const nextNodes = _cloneList(this._draftNodes);
        const nextFloors = _cloneList(this._draftFloors);
        const nextStairs = _cloneList(this._draftStairs);
        const nextOverrides = _cloneMap(this._draftNodeFloorOverrides);
        const nextBounds = this._computeDraftBounds();
        const nextUnassigned = nextFloors.length
          ? nextNodes
              .filter((n) => n && n.id && !n.floor_id)
              .map((n) => String(n.id))
              .sort()
          : [];
        this._snapshot = {
          ...this._snapshot,
          bounds: nextBounds,
          rooms: nextRooms,
          room_layouts: roomLayouts,
          node_positions: nodePositions,
          inferred_walls: _cloneList(this._draftWalls),
          nodes: nextNodes,
          node_floor_overrides: nextOverrides,
          stairs: nextStairs,
          floors: nextFloors,
          unassigned_nodes: nextUnassigned,
        };
      }
      this._editMode = false;
      this._dragState = null;
      this._draftRooms = [];
      this._selectedNodeId = null;
      this._selectedRoomId = null;
      this._selectedStairIndex = null;
      this._notice = "Plan enregistré.";
      this._noticeError = false;
    } catch (err) {
      const msg = err && err.message ? err.message : "accès refusé";
      this._notice = `Erreur d'enregistrement : ${msg}`;
      this._noticeError = true;
    } finally {
      this._saving = false;
      this._render();
    }
  }

  _setNodeFloorOverride(nodeId, floorId) {
    if (!this._editMode || !nodeId) {
      return;
    }
    const cleanFloor = floorId ? String(floorId).trim() : "";
    const floors = this._getSortedFloors(this._draftFloors);
    const floorObj = floors.find((f) => f.floor_id === cleanFloor) || null;
    const elev = floorObj ? floorObj.elevation_m : 0.0;

    if (cleanFloor) {
      this._draftNodeFloorOverrides[nodeId] = cleanFloor;
    } else {
      delete this._draftNodeFloorOverrides[nodeId];
    }

    let node = this._draftNodes.find((n) => n && String(n.id) === nodeId);
    if (!node) {
      const bounds = (this._snapshot && this._snapshot.bounds) || {};
      const cx = Math.round(((Number(bounds.width_m) || 10) / 2) * 100) / 100;
      const cy = Math.round(((Number(bounds.height_m) || 6) / 2) * 100) / 100;
      node = { id: nodeId, x: cx, y: cy };
      this._draftNodes.push(node);
    }

    if (cleanFloor) {
      node.floor_id = cleanFloor;
      node.z = elev;
    } else {
      node.floor_id = null;
      node.ha_floor_id = null;
      node.z = 0;
    }

    this._render();
  }

  _addStairPortal() {
    if (!this._editMode) {
      return;
    }
    const floors = this._getSortedFloors(this._draftFloors);
    const bounds = (this._snapshot && this._snapshot.bounds) || {};
    const cx = Math.round(((Number(bounds.width_m) || 10) / 2) * 100) / 100;
    const cy = Math.round(((Number(bounds.height_m) || 6) / 2) * 100) / 100;

    const activeFloor =
      this._selectedFloorId || (floors[0] ? floors[0].floor_id : "rdc");
    let targetFloor = activeFloor;
    if (floors.length >= 2) {
      const idx = floors.findIndex((f) => f.floor_id === activeFloor);
      if (idx >= 0 && idx + 1 < floors.length) {
        targetFloor = floors[idx + 1].floor_id;
      } else if (idx > 0) {
        targetFloor = floors[idx - 1].floor_id;
      } else {
        targetFloor = floors[1].floor_id;
      }
    }

    const existingIds = new Set(
      this._draftStairs.map((s) => (s && s.id ? String(s.id) : ""))
    );
    let seq = this._draftStairs.length + 1;
    let stairId = `stair_${seq}`;
    while (existingIds.has(stairId)) {
      seq += 1;
      stairId = `stair_${seq}`;
    }

    this._draftStairs.push({
      id: stairId,
      x: cx,
      y: cy,
      from_floor: activeFloor,
      to_floor: targetFloor,
      radius_m: 1.2,
    });
    this._selectedStairIndex = this._draftStairs.length - 1;
    this._selectedNodeId = null;
    this._render();
  }

  _deleteStairPortal(index) {
    if (!this._editMode || index < 0 || index >= this._draftStairs.length) {
      return;
    }
    this._draftStairs.splice(index, 1);
    if (this._selectedStairIndex === index) {
      this._selectedStairIndex = null;
    } else if (
      this._selectedStairIndex !== null &&
      this._selectedStairIndex > index
    ) {
      this._selectedStairIndex -= 1;
    }
    this._render();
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

    const bounds = this._editMode
      ? this._computeDraftBounds()
      : (this._snapshot && this._snapshot.bounds) || {};
    const maxW = this._editMode
      ? Math.max(Number(bounds.width_m) || 12, 40)
      : Math.max(1, Number(bounds.width_m) || 12);
    const maxH = this._editMode
      ? Math.max(Number(bounds.height_m) || 8, 40)
      : Math.max(1, Number(bounds.height_m) || 8);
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
    } else if (kind === "stair" && this._draftStairs[index]) {
      this._draftStairs[index].x = coords[0];
      this._draftStairs[index].y = coords[1];
    } else if (kind === "room-move" && this._draftRooms[index]) {
      const { startX, startY, origPolygon, origBBox } = this._dragState;
      const dx = Math.max(-origBBox.x, coords[0] - startX);
      const dy = Math.max(-origBBox.y, coords[1] - startY);
      const movedPoly = origPolygon.map((pt) => [
        Math.round((Number(pt[0]) + dx) * 100) / 100,
        Math.round((Number(pt[1]) + dy) * 100) / 100,
      ]);
      const room = this._draftRooms[index];
      room.polygon = movedPoly;
      room.x = Math.round((origBBox.x + dx) * 100) / 100;
      room.y = Math.round((origBBox.y + dy) * 100) / 100;
      room.width_m = origBBox.width_m;
      room.height_m = origBBox.height_m;
      this._renderRooms(this._draftRooms, (this._snapshot && this._snapshot.targets) || []);
    } else if (kind === "room-resize" && this._draftRooms[index]) {
      const { origPolygon, origBBox } = this._dragState;
      const newW = Math.round(Math.max(0.8, coords[0] - origBBox.x) * 100) / 100;
      const newH = Math.round(Math.max(0.8, coords[1] - origBBox.y) * 100) / 100;
      const sx = newW / Math.max(0.1, origBBox.width_m);
      const sy = newH / Math.max(0.1, origBBox.height_m);
      const resizedPoly = origPolygon.map((pt) => [
        Math.round((origBBox.x + (Number(pt[0]) - origBBox.x) * sx) * 100) / 100,
        Math.round((origBBox.y + (Number(pt[1]) - origBBox.y) * sy) * 100) / 100,
      ]);
      const room = this._draftRooms[index];
      room.polygon = resizedPoly;
      room.x = origBBox.x;
      room.y = origBBox.y;
      room.width_m = newW;
      room.height_m = newH;
      this._renderRooms(this._draftRooms, (this._snapshot && this._snapshot.targets) || []);
    }
    this._renderWallsStairsAndNodes();
    this._renderTargets((this._snapshot && this._snapshot.targets) || []);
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
    const wasRoomDrag =
      this._dragState.kind === "room-move" ||
      this._dragState.kind === "room-resize" ||
      this._dragState.kind === "node";
    this._dragState = null;
    if (wasRoomDrag && this._editMode) {
      this._render();
    }
  }

  _belongsToFloor(itemFloorId, activeFloorId, defaultFloorId) {
    if (!this._isMultiFloor()) {
      return true;
    }
    if (!itemFloorId) {
      return activeFloorId === defaultFloorId;
    }
    return String(itemFloorId) === activeFloorId;
  }

  _render() {
    if (!this._domBuilt) {
      return;
    }
    this._syncSelectedFloor();
    this._renderHeader();
    this._renderFloorBar();

    const snap = this._snapshot || {
      bounds: { width_m: 11.5, height_m: 8.2 },
      rooms: [],
      inferred_walls: [],
      nodes: [],
      stairs: [],
      targets: [],
    };
    const bounds = this._editMode
      ? this._computeDraftBounds()
      : snap.bounds || { width_m: 11.5, height_m: 8.2 };
    const widthM = Math.max(1, Number(bounds.width_m) || 11.5);
    const heightM = Math.max(1, Number(bounds.height_m) || 8.2);
    const is3d = this._viewMode === "3d" && this._isMultiFloor() && !this._editMode;

    this._svg.hidden = is3d;
    this._isoWrap.hidden = !is3d;

    if (is3d) {
      this._renderIsometric3d(snap, widthM, heightM);
    } else {
      const pad = 0.6;
      this._svg.setAttribute(
        "viewBox",
        `${-pad} ${-pad} ${widthM + 2 * pad} ${heightM + 2 * pad}`
      );
      this._renderGrid(widthM, heightM);
      const activeRooms = this._editMode ? this._draftRooms : snap.rooms || [];
      this._renderRooms(activeRooms, snap.targets || []);
      this._renderWallsStairsAndNodes();
      this._renderTargets(snap.targets || []);
      this._renderEditHandles();
    }

    this._renderEditPanel();
  }

  _renderHeader() {
    this._statusPill.classList.toggle("live", this._connected);
    this._statusText.textContent = this._connected ? "Live" : "Hors ligne";

    const targets = (this._snapshot && this._snapshot.targets) || [];
    const count = targets.length;
    this._presenceEl.textContent =
      count <= 1 ? `${count} présence` : `${count} présences`;

    const unassigned = this._getUnassignedNodeIds();
    const showUnassignedBadge = !this._editMode && unassigned.length > 0;
    this._unassignedBtn.hidden = !showUnassignedBadge;
    if (showUnassignedBadge) {
      this._unassignedBtn.textContent =
        unassigned.length === 1
          ? "1 prise sans étage"
          : `${unassigned.length} prises sans étage`;
    }

    const multi = this._isMultiFloor();
    this._viewToggleWrap.hidden = !multi;
    if (multi) {
      const is3d = this._viewMode === "3d" && !this._editMode;
      this._btn2d.classList.toggle("active", !is3d);
      this._btn3d.classList.toggle("active", is3d);
      this._btn2d.setAttribute("aria-pressed", String(!is3d));
      this._btn3d.setAttribute("aria-pressed", String(is3d));
      this._btn3d.disabled = this._editMode;
    }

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

    this._renderResidentsBar();
  }

  _renderResidentsBar() {
    if (!this._residentsBarEl) {
      return;
    }
    const snap = this._snapshot || {};
    const people = Array.isArray(snap.known_people) ? snap.known_people : [];
    this._residentsBarEl.replaceChildren();
    if (people.length === 0) {
      this._residentsBarEl.hidden = true;
      return;
    }
    this._residentsBarEl.hidden = false;
    for (const person of people) {
      if (!person || typeof person !== "object") {
        continue;
      }
      const rawState = String(person.state || "unknown").toLowerCase();
      const stateCls =
        rawState === "home"
          ? "home"
          : rawState === "not_home"
            ? "not_home"
            : "unknown";
      const pill = document.createElement("span");
      pill.className = `resident-pill ${stateCls}`;
      const dot = document.createElement("span");
      dot.className = "resident-dot";
      if (stateCls === "unknown") {
        dot.textContent = "?";
      }
      const label = document.createElement("span");
      label.textContent = String(
        person.name || person.entity_id || person.id || ""
      );
      pill.append(dot, label);
      this._residentsBarEl.appendChild(pill);
    }
  }

  _renderFloorBar() {
    const floors = this._getSortedFloors();
    this._floorBarEl.replaceChildren();
    if (!floors.length) {
      this._floorBarEl.hidden = true;
      return;
    }
    this._floorBarEl.hidden = false;

    const snap = this._snapshot || {};
    const targets = Array.isArray(snap.targets) ? snap.targets : [];
    const defaultFloorId = this._getDefaultFloorId(floors);
    const countsByFloor = new Map();
    for (const f of floors) {
      countsByFloor.set(f.floor_id, 0);
    }
    for (const t of targets) {
      const fid = t && t.floor_id ? String(t.floor_id) : defaultFloorId;
      if (fid && countsByFloor.has(fid)) {
        countsByFloor.set(fid, countsByFloor.get(fid) + 1);
      }
    }

    for (const floor of floors) {
      const btn = document.createElement("button");
      btn.type = "button";
      const isActive = floor.floor_id === this._selectedFloorId;
      btn.className = `floor-tab${isActive ? " active" : ""}`;
      btn.setAttribute("data-floor-id", floor.floor_id);
      btn.addEventListener("click", () => this._selectFloor(floor.floor_id));

      const nameSpan = document.createElement("span");
      nameSpan.textContent = floor.name;

      const tCount = countsByFloor.get(floor.floor_id) || 0;
      const badge = document.createElement("span");
      badge.className = `floor-count${tCount > 0 ? " has-targets" : ""}`;
      badge.textContent = String(tCount);

      btn.append(nameSpan, badge);
      this._floorBarEl.appendChild(btn);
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

    const floors = this._getSortedFloors();
    const defaultFloorId = this._getDefaultFloorId(floors);
    const activeFloorId = this._selectedFloorId || defaultFloorId;

    const visibleTargets = targets.filter((t) =>
      this._belongsToFloor(t && t.floor_id, activeFloorId, defaultFloorId)
    );
    const occupiedAreas = new Set(
      visibleTargets.map((t) => t.area_id).filter((id) => Boolean(id))
    );

    rooms.forEach((room, roomIndex) => {
      if (
        !this._belongsToFloor(
          room && room.floor_id,
          activeFloorId,
          defaultFloorId
        )
      ) {
        return;
      }
      const poly = Array.isArray(room.polygon) ? room.polygon : [];
      if (poly.length < 3) {
        return;
      }
      const aid = room.area_id ? String(room.area_id) : "";
      const isSelected = this._editMode && aid && this._selectedRoomId === aid;
      const pointsAttr = poly.map((p) => `${p[0]},${p[1]}`).join(" ");
      const isOccupied = occupiedAreas.has(room.area_id);
      const polyEl = _svgEl("polygon", {
        points: pointsAttr,
        class: `room-poly${isOccupied ? " occupied" : ""}${this._editMode ? " editable" : ""}${isSelected ? " selected" : ""}`,
        "data-area-id": aid,
      });
      if (this._editMode && aid) {
        polyEl.addEventListener("pointerdown", (ev) => {
          ev.stopPropagation();
          const coords = this._clientToMeters(ev.clientX, ev.clientY);
          const bbox = this._computePolygonBBox(poly);
          if (!coords || !bbox) {
            return;
          }
          this._selectedRoomId = aid;
          this._selectedNodeId = null;
          this._selectedStairIndex = null;
          this._dragState = {
            kind: "room-move",
            index: roomIndex,
            startX: coords[0],
            startY: coords[1],
            origPolygon: _cloneList(poly),
            origBBox: bbox,
          };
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
          this._renderEditPanel();
          this._renderEditHandles();
        });
      }
      layer.appendChild(polyEl);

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
    });
  }

  _renderWallsStairsAndNodes() {
    const snap = this._snapshot || {};
    const walls = this._editMode ? this._draftWalls : snap.inferred_walls || [];
    const nodes = this._editMode ? this._draftNodes : snap.nodes || [];
    const stairs = this._editMode ? this._draftStairs : snap.stairs || [];

    const floors = this._getSortedFloors();
    const defaultFloorId = this._getDefaultFloorId(floors);
    const activeFloorId = this._selectedFloorId || defaultFloorId;
    const floorMap = new Map(floors.map((f) => [f.floor_id, f]));

    const wallLayer = this._layers.walls;
    wallLayer.replaceChildren();
    for (const wall of walls) {
      if (!Array.isArray(wall.from) || !Array.isArray(wall.to)) {
        continue;
      }
      if (
        !this._belongsToFloor(
          wall && wall.floor_id,
          activeFloorId,
          defaultFloorId
        )
      ) {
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

    const stairLayer = this._layers.stairs;
    stairLayer.replaceChildren();
    stairs.forEach((stair, index) => {
      if (!stair || stair.x === undefined || stair.y === undefined) {
        return;
      }
      const fromFloor = stair.from_floor ? String(stair.from_floor) : "";
      const toFloor = stair.to_floor ? String(stair.to_floor) : "";
      if (
        this._isMultiFloor() &&
        fromFloor !== activeFloorId &&
        toFloor !== activeFloorId
      ) {
        return;
      }

      const sx = Number(stair.x) || 0;
      const sy = Number(stair.y) || 0;
      const radius = Math.max(0.2, Number(stair.radius_m) || 1.2);
      const isSelected = this._editMode && this._selectedStairIndex === index;

      stairLayer.appendChild(
        _svgEl("circle", {
          cx: sx,
          cy: sy,
          r: radius,
          class: "stair-radius",
        })
      );

      const badge = _svgEl("rect", {
        x: sx - 0.24,
        y: sy - 0.24,
        width: 0.48,
        height: 0.48,
        rx: 0.08,
        class: `stair-badge${isSelected ? " selected" : ""}`,
      });
      if (this._editMode) {
        badge.addEventListener("click", (ev) => {
          ev.stopPropagation();
          this._selectedStairIndex = index;
          this._selectedNodeId = null;
          this._render();
        });
      }
      stairLayer.appendChild(badge);

      const d = `M ${sx - 0.14} ${sy + 0.12} L ${sx - 0.04} ${sy + 0.12} L ${sx - 0.04} ${sy + 0.02} L ${sx + 0.05} ${sy + 0.02} L ${sx + 0.05} ${sy - 0.08} L ${sx + 0.15} ${sy - 0.08}`;
      stairLayer.appendChild(_svgEl("path", { d, class: "stair-steps" }));

      let targetFloorLabel = "";
      if (this._isMultiFloor()) {
        const otherId = fromFloor === activeFloorId ? toFloor : fromFloor;
        const activeMeta = floorMap.get(activeFloorId);
        const otherMeta = floorMap.get(otherId);
        const arrow =
          activeMeta && otherMeta
            ? otherMeta.level > activeMeta.level
              ? "↑ "
              : otherMeta.level < activeMeta.level
                ? "↓ "
                : "↔ "
            : "";
        targetFloorLabel = `${arrow}${otherMeta ? otherMeta.name : otherId}`;
      } else {
        targetFloorLabel = stair.id || "Escalier";
      }

      const label = _svgEl("text", {
        x: sx,
        y: sy - 0.34,
        class: "stair-label",
      });
      label.textContent = targetFloorLabel;
      stairLayer.appendChild(label);
    });

    const nodeLayer = this._layers.nodes;
    nodeLayer.replaceChildren();
    for (const node of nodes) {
      if (!node || node.x === undefined || node.y === undefined) {
        continue;
      }
      const isUnassigned = this._isMultiFloor() && !node.floor_id;
      const visibleOnFloor = this._isMultiFloor()
        ? String(node.floor_id || "") === activeFloorId ||
          (this._editMode && isUnassigned)
        : true;
      if (!visibleOnFloor) {
        continue;
      }

      const nid = String(node.id || "");
      const isSelected = this._editMode && this._selectedNodeId === nid;
      const dotClass = `node-dot${isUnassigned ? " unassigned" : ""}${isSelected ? " selected" : ""}`;
      const dot = _svgEl("circle", {
        cx: node.x,
        cy: node.y,
        r: 0.13,
        class: dotClass,
      });
      if (this._editMode && nid) {
        dot.addEventListener("click", (ev) => {
          ev.stopPropagation();
          this._selectedNodeId = nid;
          this._selectedStairIndex = null;
          this._render();
        });
      }
      nodeLayer.appendChild(dot);

      const label = _svgEl("text", {
        x: node.x,
        y: Number(node.y) - 0.22,
        class: "node-label",
      });
      label.textContent = isUnassigned ? `${nid} (?)` : nid;
      nodeLayer.appendChild(label);
    }
  }

  _getTargetSensors(target) {
    const sensors = [];
    const seen = new Set();
    const pushSensor = (raw) => {
      const sid = raw !== undefined && raw !== null ? String(raw).trim() : "";
      if (sid && !seen.has(sid)) {
        seen.add(sid);
        sensors.push(sid);
      }
    };
    if (target && target.primary_sensor) {
      pushSensor(target.primary_sensor);
    }
    if (target && Array.isArray(target.detected_by)) {
      for (const item of target.detected_by) {
        pushSensor(item);
      }
    }
    return sensors;
  }

  _formatSensorSummary(sensors) {
    if (!Array.isArray(sensors) || sensors.length === 0) {
      return "";
    }
    if (sensors.length <= 2) {
      return sensors.join(", ");
    }
    return `${sensors.slice(0, 2).join(", ")} +${sensors.length - 2}`;
  }

  _renderTargets(targets) {
    const detectionsLayer = this._layers.detections;
    if (detectionsLayer) {
      detectionsLayer.replaceChildren();
    }
    const trailsLayer = this._layers.trails;
    trailsLayer.replaceChildren();
    const targetsLayer = this._layers.targets;

    const floors = this._getSortedFloors();
    const defaultFloorId = this._getDefaultFloorId(floors);
    const activeFloorId = this._selectedFloorId || defaultFloorId;

    const snap = this._snapshot || {};
    const nodes = this._editMode ? this._draftNodes : snap.nodes || [];
    const nodesById = new Map();
    for (const node of nodes) {
      if (!node || node.x === undefined || node.y === undefined) {
        continue;
      }
      const nx = Number(node.x);
      const ny = Number(node.y);
      if (!Number.isFinite(nx) || !Number.isFinite(ny)) {
        continue;
      }
      if (
        this._isMultiFloor() &&
        String(node.floor_id || "") !== activeFloorId
      ) {
        continue;
      }
      const nid = node.id ? String(node.id).trim() : "";
      if (nid) {
        nodesById.set(nid, { x: nx, y: ny });
      }
      const nName = node.name ? String(node.name).trim() : "";
      if (nName && !nodesById.has(nName)) {
        nodesById.set(nName, { x: nx, y: ny });
      }
    }

    const existingGroups = new Map();
    for (const child of targetsLayer.children) {
      const tid = child.getAttribute("data-target-id");
      if (tid) {
        existingGroups.set(tid, child);
      }
    }

    const activeIds = new Set();
    for (const target of targets) {
      if (
        !this._belongsToFloor(
          target && target.floor_id,
          activeFloorId,
          defaultFloorId
        )
      ) {
        continue;
      }
      const tid = String(target.id || "");
      if (!tid) {
        continue;
      }
      activeIds.add(tid);

      const x = Number(target.x) || 0;
      const y = Number(target.y) || 0;
      const accuracy = Math.max(0.2, Number(target.accuracy_m) || 0.6);
      const state = target.state === "static" ? "static" : "moving";
      const sensors = this._getTargetSensors(target);
      const primarySensor =
        target && target.primary_sensor
          ? String(target.primary_sensor).trim()
          : sensors[0] || "";

      if (detectionsLayer && sensors.length > 0) {
        for (const sensorId of sensors) {
          const nodePos = nodesById.get(sensorId);
          if (!nodePos) {
            continue;
          }
          const isPrimary = primarySensor && sensorId === primarySensor;
          detectionsLayer.appendChild(
            _svgEl("line", {
              x1: nodePos.x,
              y1: nodePos.y,
              x2: x,
              y2: y,
              class: `detection-link${isPrimary ? " primary" : ""}`,
              "data-target-id": tid,
              "data-sensor-id": sensorId,
            })
          );
        }
      }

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
        const titleEl = _svgEl("title");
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
        const sensorLabel = _svgEl("text", {
          x: 0,
          y: -0.24,
          class: "target-sensors-label",
        });
        group.append(titleEl, halo, pulse, dot, label, sensorLabel);
        targetsLayer.appendChild(group);
      }

      const displayName =
        target && target.display_name
          ? String(target.display_name).trim()
          : tid;
      group.style.transform = `translate(${x}px, ${y}px)`;
      group.setAttribute("data-detected-by", sensors.join(","));
      const [titleEl, halo, pulse, dot, label, sensorLabel] = group.children;
      if (titleEl) {
        titleEl.textContent =
          sensors.length > 0
            ? `${displayName} • ${sensors.join(", ")}`
            : displayName;
      }
      halo.setAttribute("r", String(accuracy));
      pulse.style.display = state === "moving" ? "" : "none";
      dot.setAttribute("class", `target-dot ${state}`);
      if (label) {
        label.textContent = displayName;
      }
      if (label && sensorLabel) {
        if (sensors.length > 0) {
          label.setAttribute("y", "-0.44");
          sensorLabel.setAttribute("y", "-0.24");
          sensorLabel.textContent = this._formatSensorSummary(sensors);
        } else {
          label.setAttribute("y", "-0.28");
          sensorLabel.textContent = "";
        }
      }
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

    const floors = this._getSortedFloors();
    const defaultFloorId = this._getDefaultFloorId(floors);
    const activeFloorId = this._selectedFloorId || defaultFloorId;

    const bindDrag = (el, state, onSelect) => {
      el.addEventListener("pointerdown", (ev) => {
        ev.stopPropagation();
        if (typeof onSelect === "function") {
          onSelect();
        }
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

    this._draftRooms.forEach((room, index) => {
      if (
        !this._belongsToFloor(
          room && room.floor_id,
          activeFloorId,
          defaultFloorId
        )
      ) {
        return;
      }
      const bbox = this._computePolygonBBox(room && room.polygon);
      if (!bbox) {
        return;
      }
      const aid = room.area_id ? String(room.area_id) : "";
      const isSelected = Boolean(aid && this._selectedRoomId === aid);
      const handle = _svgEl("rect", {
        x: bbox.x + bbox.width_m - 0.14,
        y: bbox.y + bbox.height_m - 0.14,
        width: 0.28,
        height: 0.28,
        rx: 0.05,
        class: `edit-handle room-resize-handle${isSelected ? " selected" : ""}`,
        "data-room-id": aid,
      });
      bindDrag(
        handle,
        {
          kind: "room-resize",
          index,
          origBBox: bbox,
          origPolygon: _cloneList(room.polygon),
        },
        () => {
          if (aid && this._selectedRoomId !== aid) {
            this._selectedRoomId = aid;
            this._selectedNodeId = null;
            this._selectedStairIndex = null;
            this._renderEditPanel();
          }
        }
      );
      layer.appendChild(handle);
    });

    this._draftNodes.forEach((node, index) => {
      if (!node || node.x === undefined || node.y === undefined) {
        return;
      }
      const isUnassigned = this._isMultiFloor() && !node.floor_id;
      const visible = this._isMultiFloor()
        ? String(node.floor_id || "") === activeFloorId || isUnassigned
        : true;
      if (!visible) {
        return;
      }
      const nid = String(node.id || "");
      const isSelected = this._selectedNodeId === nid;
      const handle = _svgEl("circle", {
        cx: node.x,
        cy: node.y,
        r: 0.2,
        class: `edit-handle${isSelected ? " selected" : ""}`,
      });
      bindDrag(handle, { kind: "node", index }, () => {
        if (nid && this._selectedNodeId !== nid) {
          this._selectedNodeId = nid;
          this._selectedRoomId = null;
          this._selectedStairIndex = null;
          this._renderEditPanel();
        }
      });
      layer.appendChild(handle);
    });

    this._draftWalls.forEach((wall, index) => {
      if (
        !this._belongsToFloor(
          wall && wall.floor_id,
          activeFloorId,
          defaultFloorId
        )
      ) {
        return;
      }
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

    this._draftStairs.forEach((stair, index) => {
      if (!stair || stair.x === undefined || stair.y === undefined) {
        return;
      }
      const fromFloor = stair.from_floor ? String(stair.from_floor) : "";
      const toFloor = stair.to_floor ? String(stair.to_floor) : "";
      if (
        this._isMultiFloor() &&
        fromFloor !== activeFloorId &&
        toFloor !== activeFloorId
      ) {
        return;
      }
      const isSelected = this._selectedStairIndex === index;
      const handle = _svgEl("circle", {
        cx: stair.x,
        cy: stair.y,
        r: 0.22,
        class: `edit-handle stair-handle${isSelected ? " selected" : ""}`,
      });
      bindDrag(handle, { kind: "stair", index }, () => {
        if (this._selectedStairIndex !== index) {
          this._selectedStairIndex = index;
          this._selectedNodeId = null;
          this._selectedRoomId = null;
          this._renderEditPanel();
        }
      });
      layer.appendChild(handle);
    });
  }

  _renderIsometric3d(snap, widthM, heightM) {
    const floors = this._getSortedFloors();
    const defaultFloorId = this._getDefaultFloorId(floors);
    const rooms = Array.isArray(snap.rooms) ? snap.rooms : [];
    const walls = Array.isArray(snap.inferred_walls) ? snap.inferred_walls : [];
    const nodes = Array.isArray(snap.nodes) ? snap.nodes : [];
    const stairs = Array.isArray(snap.stairs) ? snap.stairs : [];
    const targets = Array.isArray(snap.targets) ? snap.targets : [];

    const pad = 0.4;
    const vbW = widthM + 2 * pad;
    const vbH = heightM + 2 * pad;
    const viewBoxStr = `${-pad} ${-pad} ${vbW} ${vbH}`;

    const zGap = floors.length > 3 ? 52 : 68;
    const baseOffset = -((floors.length - 1) * zGap) / 2;
    const aspectPct = Math.max(42, Math.min(82, (heightM / widthM) * 100));
    this._isoStage.style.height = `${Math.max(300, 210 + floors.length * 52)}px`;
    this._isoStack.style.aspectRatio = `${widthM} / ${heightM}`;
    this._isoStack.style.minHeight = `${Math.round(aspectPct * 2)}px`;

    const signature = `${floors.map((f) => f.floor_id).join("|")}@${widthM}x${heightM}`;
    if (this._isoSignature !== signature) {
      this._isoStack.replaceChildren();
      this._isoLayersByFloor.clear();
      this._isoSignature = signature;

      floors.forEach((floor, idx) => {
        const layerEl = document.createElement("div");
        layerEl.className = "iso-floor-layer";
        layerEl.setAttribute("data-floor-id", floor.floor_id);
        layerEl.style.transform = `translateZ(${baseOffset + idx * zGap}px)`;
        layerEl.addEventListener("click", (ev) => {
          ev.stopPropagation();
          this._selectFloor(floor.floor_id);
        });

        const svg = _svgEl("svg", {
          class: "iso-floor-svg",
          viewBox: viewBoxStr,
          preserveAspectRatio: "xMidYMid meet",
        });
        const gRooms = _svgEl("g", { class: "iso-rooms" });
        const gWalls = _svgEl("g", { class: "iso-walls" });
        const gStairs = _svgEl("g", { class: "iso-stairs" });
        const gNodes = _svgEl("g", { class: "iso-nodes" });
        const gTargets = _svgEl("g", { class: "iso-targets" });
        svg.append(gRooms, gWalls, gStairs, gNodes, gTargets);

        const labelEl = document.createElement("div");
        labelEl.className = "iso-floor-label";

        layerEl.append(svg, labelEl);
        this._isoStack.appendChild(layerEl);
        this._isoLayersByFloor.set(floor.floor_id, {
          layerEl,
          labelEl,
          gRooms,
          gWalls,
          gStairs,
          gNodes,
          gTargets,
        });
      });
    }

    // Clear old stair connector overlays before redrawing them cleanly.
    const oldConnectors = this._isoStack.querySelectorAll(
      ".iso-stair-connector"
    );
    oldConnectors.forEach((el) => el.remove());

    const floorIdxById = new Map(floors.map((f, i) => [f.floor_id, i]));
    for (const stair of stairs) {
      if (!stair || stair.x === undefined || stair.y === undefined) {
        continue;
      }
      const idxA = floorIdxById.get(String(stair.from_floor || ""));
      const idxB = floorIdxById.get(String(stair.to_floor || ""));
      if (idxA === undefined || idxB === undefined || idxA === idxB) {
        continue;
      }
      const zLow = baseOffset + Math.min(idxA, idxB) * zGap;
      const zHigh = baseOffset + Math.max(idxA, idxB) * zGap;
      const span = Math.max(12, zHigh - zLow);
      const leftPct = ((Number(stair.x) + pad) / vbW) * 100;
      const topPct = ((Number(stair.y) + pad) / vbH) * 100;

      const connector = document.createElement("div");
      connector.className = "iso-stair-connector";
      connector.style.left = `${leftPct.toFixed(2)}%`;
      connector.style.top = `${topPct.toFixed(2)}%`;
      connector.style.height = `${span}px`;
      connector.style.transform = `translateZ(${zLow}px) rotateX(90deg)`;
      this._isoStack.appendChild(connector);
    }

    for (const floor of floors) {
      const refs = this._isoLayersByFloor.get(floor.floor_id);
      if (!refs) {
        continue;
      }
      const fid = floor.floor_id;
      refs.layerEl.classList.toggle("selected", fid === this._selectedFloorId);

      const floorTargets = targets.filter(
        (t) => (t && t.floor_id ? String(t.floor_id) : defaultFloorId) === fid
      );
      refs.labelEl.textContent =
        floorTargets.length > 0
          ? `${floor.name} (${floorTargets.length})`
          : floor.name;

      const occupied = new Set(
        floorTargets.map((t) => t.area_id).filter(Boolean)
      );

      refs.gRooms.replaceChildren();
      for (const room of rooms) {
        const rFid = room && room.floor_id ? String(room.floor_id) : defaultFloorId;
        if (rFid !== fid || !Array.isArray(room.polygon) || room.polygon.length < 3) {
          continue;
        }
        const pts = room.polygon.map((p) => `${p[0]},${p[1]}`).join(" ");
        refs.gRooms.appendChild(
          _svgEl("polygon", {
            points: pts,
            class: `room-poly${occupied.has(room.area_id) ? " occupied" : ""}`,
          })
        );
      }

      refs.gWalls.replaceChildren();
      for (const wall of walls) {
        const wFid = wall && wall.floor_id ? String(wall.floor_id) : defaultFloorId;
        if (wFid !== fid || !Array.isArray(wall.from) || !Array.isArray(wall.to)) {
          continue;
        }
        const wType =
          wall.type === "load_bearing" ? "load_bearing" : "partition";
        refs.gWalls.appendChild(
          _svgEl("line", {
            x1: wall.from[0],
            y1: wall.from[1],
            x2: wall.to[0],
            y2: wall.to[1],
            class: `wall-line ${wType}`,
          })
        );
      }

      refs.gStairs.replaceChildren();
      for (const stair of stairs) {
        if (!stair || stair.x === undefined || stair.y === undefined) {
          continue;
        }
        if (
          String(stair.from_floor || "") !== fid &&
          String(stair.to_floor || "") !== fid
        ) {
          continue;
        }
        refs.gStairs.appendChild(
          _svgEl("rect", {
            x: Number(stair.x) - 0.22,
            y: Number(stair.y) - 0.22,
            width: 0.44,
            height: 0.44,
            rx: 0.08,
            class: "stair-badge",
          })
        );
      }

      refs.gNodes.replaceChildren();
      for (const node of nodes) {
        if (!node || node.x === undefined || node.y === undefined) {
          continue;
        }
        if (String(node.floor_id || "") !== fid) {
          continue;
        }
        refs.gNodes.appendChild(
          _svgEl("circle", {
            cx: node.x,
            cy: node.y,
            r: 0.12,
            class: "node-dot",
          })
        );
      }

      const existing = new Map();
      for (const child of refs.gTargets.children) {
        const tid = child.getAttribute("data-target-id");
        if (tid) {
          existing.set(tid, child);
        }
      }
      const activeIds = new Set();
      for (const target of floorTargets) {
        const tid = String(target.id || "");
        if (!tid) {
          continue;
        }
        activeIds.add(tid);
        let group = existing.get(tid);
        if (!group) {
          group = _svgEl("g", {
            class: "target-group",
            "data-target-id": tid,
          });
          const titleEl = _svgEl("title");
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
            r: 0.18,
            class: "target-dot",
          });
          const label = _svgEl("text", { x: 0, y: -0.3, class: "target-label" });
          label.textContent = tid;
          group.append(titleEl, halo, pulse, dot, label);
          refs.gTargets.appendChild(group);
        }
        const x = Number(target.x) || 0;
        const y = Number(target.y) || 0;
        const accuracy = Math.max(0.2, Number(target.accuracy_m) || 0.6);
        const state = target.state === "static" ? "static" : "moving";
        const sensors = this._getTargetSensors(target);
        const displayName =
          target && target.display_name
            ? String(target.display_name).trim()
            : tid;
        group.style.transform = `translate(${x}px, ${y}px)`;
        const [titleEl, halo, pulse, dot, label] = group.children;
        if (titleEl) {
          titleEl.textContent =
            sensors.length > 0
              ? `${displayName} • ${sensors.join(", ")}`
              : displayName;
        }
        halo.setAttribute("r", String(accuracy));
        pulse.style.display = state === "moving" ? "" : "none";
        dot.setAttribute("class", `target-dot ${state}`);
        if (label) {
          label.textContent = displayName;
        }
      }
      for (const [tid, group] of existing.entries()) {
        if (!activeIds.has(tid)) {
          group.remove();
        }
      }
    }
  }

  _buildFloorSelect(currentValue, includeUnassigned, onChange) {
    const select = document.createElement("select");
    select.className = "floor-select";
    const floors = this._getSortedFloors(this._draftFloors);

    if (includeUnassigned) {
      const optNone = document.createElement("option");
      optNone.value = "";
      optNone.textContent = "Non assigné";
      select.appendChild(optNone);
    }

    for (const floor of floors) {
      const opt = document.createElement("option");
      opt.value = floor.floor_id;
      opt.textContent = floor.name;
      select.appendChild(opt);
    }

    select.value = currentValue ? String(currentValue) : "";
    select.addEventListener("change", (ev) => onChange(ev.target.value));
    return select;
  }

  _renderEditPanel() {
    this._editPanelEl.replaceChildren();
    if (!this._editMode) {
      this._editPanelEl.hidden = true;
      return;
    }
    this._editPanelEl.hidden = false;

    const floors = this._getSortedFloors(this._draftFloors);
    const unassignedIds = this._getUnassignedNodeIds();

    // 1. Priority Unassigned Nodes
    if (floors.length > 0 && unassignedIds.length > 0) {
      const sec = document.createElement("div");
      sec.className = "edit-section";
      const head = document.createElement("div");
      head.className = "edit-section-head";
      const title = document.createElement("span");
      title.className = "edit-section-title warn";
      title.textContent = `Prises sans étage (${unassignedIds.length})`;
      head.appendChild(title);
      sec.appendChild(head);

      for (const nid of unassignedIds) {
        const row = document.createElement("div");
        row.className = `edit-row${this._selectedNodeId === nid ? " selected" : ""}`;
        const label = document.createElement("span");
        label.className = "edit-row-label";
        label.textContent = nid;

        const controls = document.createElement("div");
        controls.className = "edit-row-controls";
        const select = this._buildFloorSelect("", true, (val) =>
          this._setNodeFloorOverride(nid, val)
        );
        controls.appendChild(select);
        row.append(label, controls);
        sec.appendChild(row);
      }
      this._editPanelEl.appendChild(sec);
    }

    // 2. Selected Room on Plan
    if (this._selectedRoomId) {
      const selectedRoom = this._draftRooms.find(
        (r) => r && String(r.area_id) === this._selectedRoomId
      );
      if (selectedRoom) {
        const bbox = this._computePolygonBBox(selectedRoom.polygon);
        const sec = document.createElement("div");
        sec.className = "edit-section";
        const title = document.createElement("span");
        title.className = "edit-section-title";
        title.textContent = "Pièce sélectionnée";
        sec.appendChild(title);

        const row = document.createElement("div");
        row.className = "edit-row selected";
        const label = document.createElement("span");
        label.className = "edit-row-label";
        const dimsText = bbox
          ? ` (${bbox.width_m.toFixed(1)}×${bbox.height_m.toFixed(1)} m)`
          : "";
        label.textContent = `${selectedRoom.name || selectedRoom.area_id}${dimsText}`;

        const controls = document.createElement("div");
        controls.className = "edit-row-controls";
        if (floors.length > 0) {
          const currentFloor = selectedRoom.floor_id
            ? String(selectedRoom.floor_id)
            : "";
          const select = this._buildFloorSelect(currentFloor, true, (val) =>
            this._setRoomFloor(String(selectedRoom.area_id), val)
          );
          controls.appendChild(select);
        }
        row.append(label, controls);
        sec.appendChild(row);
        this._editPanelEl.appendChild(sec);
      }
    }

    // 2b. Rooms Floor List
    if (floors.length > 0 && this._draftRooms.length > 0) {
      const sec = document.createElement("div");
      sec.className = "edit-section";
      const head = document.createElement("div");
      head.className = "edit-section-head";
      const title = document.createElement("span");
      title.className = "edit-section-title";
      title.textContent = `Pièces (${this._draftRooms.length})`;
      head.appendChild(title);
      sec.appendChild(head);

      for (const room of this._draftRooms) {
        const aid = room && room.area_id ? String(room.area_id) : "";
        if (!aid) {
          continue;
        }
        const row = document.createElement("div");
        row.className = `edit-row${this._selectedRoomId === aid ? " selected" : ""}`;
        const label = document.createElement("span");
        label.className = "edit-row-label";
        label.textContent = room.name || aid;
        label.style.cursor = "pointer";
        label.addEventListener("click", () => {
          this._selectedRoomId = aid;
          this._selectedNodeId = null;
          this._selectedStairIndex = null;
          if (room.floor_id) {
            this._selectedFloorId = String(room.floor_id);
          }
          this._render();
        });

        const controls = document.createElement("div");
        controls.className = "edit-row-controls";
        const select = this._buildFloorSelect(
          room.floor_id ? String(room.floor_id) : "",
          true,
          (val) => this._setRoomFloor(aid, val)
        );
        controls.appendChild(select);
        row.append(label, controls);
        sec.appendChild(row);
      }
      this._editPanelEl.appendChild(sec);
    }

    // 3. Selected Node on Plan
    if (floors.length > 0 && this._selectedNodeId) {
      const selectedNode = this._draftNodes.find(
        (n) => n && String(n.id) === this._selectedNodeId
      );
      if (selectedNode) {
        const sec = document.createElement("div");
        sec.className = "edit-section";
        const title = document.createElement("span");
        title.className = "edit-section-title";
        title.textContent = "Nœud sélectionné";
        sec.appendChild(title);

        const row = document.createElement("div");
        row.className = "edit-row selected";
        const label = document.createElement("span");
        label.className = "edit-row-label";
        label.textContent = String(selectedNode.id);

        const controls = document.createElement("div");
        controls.className = "edit-row-controls";
        const currentFloor = selectedNode.floor_id
          ? String(selectedNode.floor_id)
          : "";
        const select = this._buildFloorSelect(currentFloor, true, (val) =>
          this._setNodeFloorOverride(String(selectedNode.id), val)
        );
        controls.appendChild(select);
        row.append(label, controls);
        sec.appendChild(row);
        this._editPanelEl.appendChild(sec);
      }
    }

    // 3. Stairs Editor
    const stairsSec = document.createElement("div");
    stairsSec.className = "edit-section";
    const stairsHead = document.createElement("div");
    stairsHead.className = "edit-section-head";
    const stairsTitle = document.createElement("span");
    stairsTitle.className = "edit-section-title";
    stairsTitle.textContent = `Escaliers (${this._draftStairs.length})`;

    const addStairBtn = document.createElement("button");
    addStairBtn.type = "button";
    addStairBtn.className = "compact";
    addStairBtn.textContent = "+ Escalier";
    addStairBtn.addEventListener("click", () => this._addStairPortal());

    stairsHead.append(stairsTitle, addStairBtn);
    stairsSec.appendChild(stairsHead);

    if (this._draftStairs.length === 0) {
      const empty = document.createElement("div");
      empty.className = "edit-empty";
      empty.textContent =
        "Aucun escalier configuré. Ajoutez un portail pour relier deux étages.";
      stairsSec.appendChild(empty);
    } else {
      this._draftStairs.forEach((stair, index) => {
        const row = document.createElement("div");
        row.className = `edit-row${this._selectedStairIndex === index ? " selected" : ""}`;

        const label = document.createElement("span");
        label.className = "edit-row-label";
        label.textContent = stair.id || `stair_${index + 1}`;
        label.style.cursor = "pointer";
        label.addEventListener("click", () => {
          this._selectedStairIndex = index;
          this._selectedNodeId = null;
          this._render();
        });

        const controls = document.createElement("div");
        controls.className = "edit-row-controls";

        if (floors.length > 0) {
          const fromSel = this._buildFloorSelect(
            stair.from_floor || floors[0].floor_id,
            false,
            (val) => {
              this._draftStairs[index].from_floor = val;
              this._renderWallsStairsAndNodes();
              this._renderEditHandles();
            }
          );
          const arrow = document.createElement("span");
          arrow.textContent = "→";
          const toSel = this._buildFloorSelect(
            stair.to_floor || floors[0].floor_id,
            false,
            (val) => {
              this._draftStairs[index].to_floor = val;
              this._renderWallsStairsAndNodes();
              this._renderEditHandles();
            }
          );
          controls.append(fromSel, arrow, toSel);
        }

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "compact danger";
        delBtn.textContent = "Supprimer";
        delBtn.addEventListener("click", () => this._deleteStairPortal(index));
        controls.appendChild(delBtn);

        row.append(label, controls);
        stairsSec.appendChild(row);
      });
    }

    this._editPanelEl.appendChild(stairsSec);
  }
}

if (typeof customElements !== "undefined") {
  if (!customElements.get("echomap-card")) {
    customElements.define("echomap-card", EchoMapCard);
  }
}

if (typeof window !== "undefined") {
  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card && card.type === "echomap-card")) {
    window.customCards.push({
      type: "echomap-card",
      name: "EchoMap Spatial Radio Map",
      description:
        "Carte vectorielle temps réel multi-étages 2D/3D des pièces, murs inférés et occupants.",
      preview: true,
    });
  }
}

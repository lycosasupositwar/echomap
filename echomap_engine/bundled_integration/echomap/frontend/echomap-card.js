/**
 * EchoMap Lovelace Card (Phase 1 static registration stub).
 * Full vector map & target rendering is scheduled for Phase 4.
 */
class EchoMapCard extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
  }

  set hass(hass) {
    this._hass = hass;
    if (!this.shadowRoot) {
      const root = this.attachShadow({ mode: "open" });
      root.innerHTML =
        "<ha-card header='EchoMap'><div style='padding:16px'>EchoMap Phase 1 initialized.</div></ha-card>";
    }
  }

  getCardSize() {
    return 2;
  }
}

if (!customElements.get("echomap-card")) {
  customElements.define("echomap-card", EchoMapCard);
}

![EchoMap Banner](assets/echomap_banner.png)

# EchoMap — Spatial RF Map pour Home Assistant

EchoMap transforme vos nœuds Wi-Fi ESP32 (CSI + IEEE 802.11mc FTM) et vos routeurs/capteurs Zigbee existants en une **carte spatiale 2D temps réel** sous Home Assistant :

- **Reconstruction automatique du plan 2D (`map_solver.py`)** : projection MDS des distances FTM et LQI/RSSI, inférence des cloisons/murs porteurs et stabilisation d'orientation par alignement de Procrustes 2D.
- **Suivi temps réel multi-occupants (`particle_tracker.py`)** : tomographie par ombre radio (RTI) + filtre particulaire contraint (*Wasp-in-a-Box* avec portes et prises Zigbee) à 2–5 Hz sans surcharger Recorder.
- **Auto-calibration & masquage de perturbateurs (`calibration.py`)** : recalibration silencieuse (nuit calme ou absence totale `person.* -> not_home`), masquage temporaire des ventilateurs/climatisations (`fan.*`, `climate.*`), et bouton manuel `button.*` (`POST /calibrate`).
- **Carte Lovelace SVG interactive (`echomap-card.js`)** : plan vectoriel, halo de précision, traînée de déplacement et mode édition visuel (glisser-déposer des capteurs et murs).

---

## Installation native en 3 étapes (Add-on Home Assistant, sans HACS)

EchoMap est distribué comme un dépôt d'Add-on natif Home Assistant : l'Add-on installe automatiquement l'intégration `custom_components/echomap` dans `/config/custom_components/echomap/` et enregistre la carte Lovelace `/echomap/echomap-card.js`.

### 1. Ajouter le dépôt d'Add-on dans Home Assistant
1. Ouvrez **Paramètres → Modules complémentaires → Boutique des modules complémentaires**.
2. Cliquez sur le menu **⋮** (en haut à droite) → **Dépôts**.
3. Ajoutez l'URL du dépôt GitHub :
   ```text
   https://github.com/echomap/echomap
   ```

### 2. Installer et démarrer l'Add-on `EchoMap Engine`
1. Recherchez **EchoMap Engine** dans la boutique des modules complémentaires et cliquez sur **Installer**.
2. Dans l'onglet **Configuration**, vérifiez les options par défaut (`demo_mode: true`, port `8765/tcp`).
3. Démarrez l'Add-on **EchoMap Engine**, puis **redémarrez Home Assistant** la première fois afin qu'il charge l'intégration copiée dans `/config/custom_components/echomap/`.

### 3. Ajouter l'intégration `EchoMap`
1. Ouvrez **Paramètres → Appareils et services → Ajouter une intégration**.
2. Recherchez **EchoMap**.
3. Validez l'URL par défaut du moteur :
   ```text
   http://127.0.0.1:8765
   ```
   *(L'Add-on écoute sur `0.0.0.0:8765` et expose `8765/tcp` sur l'hôte HAOS).*

---

## Test immédiat en `demo_mode`

Par défaut (`demo_mode: true` dans `echomap_engine/config.yaml`), le moteur lance un scénario simulé (2 pièces : *Salon* et *Cuisine*, 1 mur porteur, 2 cibles mobiles à 4 Hz). Vous pouvez tester instantanément :
- Les entités générées : `device_tracker.*`, `binary_sensor.*`, et le bouton `button.*` (**Recalibrate RF map**).
- L'endpoint HTTP du moteur : `GET http://127.0.0.1:8765/health`, `GET http://127.0.0.1:8765/snapshot`, `POST http://127.0.0.1:8765/calibrate`.
- L'animation temps réel dans la carte Lovelace avant même de flasher vos ESP32.

---

## Ajouter la carte Lovelace `echomap-card`

L'intégration auto-enregistre `/echomap/echomap-card.js` au démarrage via `StaticPathConfig` et `add_extra_js_url` (aucune ressource Lovelace manuelle à déclarer).

Ajoutez une carte manuelle sur votre tableau de bord :

```yaml
type: custom:echomap-card
title: Plan Radio EchoMap
```

Depuis la carte, le bouton **Éditer** permet de déplacer les nœuds et ajuster les murs directement en SVG puis de sauvegarder via WebSocket (`echomap/save_layout`).

---

## Recalibration manuelle & automatique

- **Manuelle** : pressez le bouton Home Assistant **EchoMap Recalibrate** (`EchoMapCalibrateButton`), qui appelle `POST /calibrate` sur le moteur.
- **Automatique** :
  - Lorsque toutes les entités `person.*` passent à `not_home`, l'intégration déclenche silencieusement une recalibration (avec anti-rebond par défaut de `3600 s`).
  - Côté moteur (`CalibrationManager`), la ligne de base CSI/LQI peut également être mise à jour la nuit en période calme et les perturbateurs connus (`fan.*`, `climate.*`) sont masqués temporairement pendant leur fonctionnement.

---

## Exemple YAML ESPHome (`csi_ftm_node`)

Le composant externe `esphome/components/csi_ftm_node/` prend en charge la capture Wi-Fi CSI et la mesure de distance IEEE 802.11mc FTM sur ESP32-S3 / ESP32-C6 (ESP-IDF).

```yaml
esphome:
  name: echomap-salon-node
  friendly_name: EchoMap Salon Node

esp32:
  board: esp32-s3-devkitc-1
  framework:
    type: esp-idf
    sdkconfig_options:
      CONFIG_ESP_WIFI_CSI_ENABLED: "y"
      CONFIG_ESP_WIFI_FTM_ENABLE: "y"
      CONFIG_ESP_WIFI_FTM_INITIATOR_SUPPORT: "y"
      CONFIG_ESP_WIFI_FTM_RESPONDER_SUPPORT: "y"

wifi:
  ssid: !secret wifi_ssid
  password: !secret wifi_password

api:
ota:
  platform: esphome

external_components:
  - source:
      type: git
      url: https://github.com/echomap/echomap
      ref: main
    path: esphome/components
    components: [csi_ftm_node]

csi_ftm_node:
  id: salon_csi_node
  update_interval: 500ms
  sample_window_size: 128
  ftm_enabled: true
  ftm_peer_mac: "AA:BB:CC:DD:EE:FF"
  ftm_frame_count: 16
  ftm_burst_period: 2
  variance_sensor:
    name: "Salon CSI Variance"
  low_freq_energy_sensor:
    name: "Salon CSI Low Freq Energy"
  ftm_distance_sensor:
    name: "Salon FTM Distance"
```

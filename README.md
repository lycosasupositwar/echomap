![EchoMap Banner](assets/echomap_banner.png)

# EchoMap — Carte Spatiale RF Multi-Étages pour Home Assistant

EchoMap transforme vos nœuds Wi-Fi ESP32 (**CSI** + **IEEE 802.11mc FTM**) et vos routeurs/capteurs **Zigbee** existants (ZHA ou Zigbee2MQTT) en une **carte spatiale 2D et 3D isométrique temps réel** directement intégrée à Home Assistant.

---

## Architecture (Add-on natif + Intégration embarquée, sans HACS)

EchoMap est distribué via un dépôt d'Add-on natif Home Assistant :

1. **Moteur Python (`echomap_engine/`)** : serveur HTTP asynchrone (`0.0.0.0:8765`, Python 3.12 + NumPy), solveur MDS 2.5D/3D avec atténuation inter-étages, inférence de murs et filtre particulaire temps réel (*Wasp-in-a-Box*).
2. **Intégration Home Assistant (`custom_components/echomap/`)** : copiée automatiquement dans `/config/custom_components/echomap/` au démarrage de l'Add-on (`run.sh`), sans HACS.
3. **Carte Lovelace (`echomap-card.js`)** : auto-enregistrée sur `/echomap/echomap-card.js` au démarrage (`StaticPathConfig` + `add_extra_js_url`) et alimentée par l'API WebSocket Home Assistant (`echomap/subscribe_map` et `echomap/save_layout`).

---

## Fonctionnalités actuelles

- **Auto-découverte Home Assistant (`discovery.py`)** :
  - Détection automatique des étages (`floor_registry`), pièces (`area_registry`), capteurs d'ouverture (`binary_sensor.*` porte/fenêtre), capteurs ESPHome CSI/FTM (liste blanche stricte excluant les écrans NSPanel, diagnostics et vannes thermostatiques) et prises connectées Zigbee (regroupées par nom propre d'appareil, hors bridge Zigbee2MQTT).
  - Collecte non bloquante de la topologie LQI Zigbee2MQTT (`<z2m_base_topic>/bridge/request/networkmap` & `bridge/response/networkmap`, avec repli sur les attributs `linkquality`) et ZHA.
  - Génération automatique d'un plan rectangulaire initial par étage et positionnement anti-empilement des nœuds.
  - Entités de diagnostic dédiées : connectivité moteur (`binary_sensor`), mode actif (`demo` / `live` / `offline`), statut d'occupation du logement (`house_occupancy_status`), compteurs de nœuds/portes/prises sans étage, `device_tracker.*` et occupation par pièce.
- **Suivi des résidents & portes d'entrée configurables** :
  - Association automatique des cibles aux résidents (`person.*` / `device_tracker.*` mobiles, configurable via `tracked_people`), corrélation d'arrivée sur les portes d'entrée sélectionnées (`entry_door_sensors`), bandeau des résidents sur la carte et durcissement anti-faux-positifs lorsque le logement est confirmé vide.
- **Cartographie multi-étages 2.5D/3D** :
  - Gestion multi-niveaux (*Cave*, *RDC*, *1er étage*, etc.) avec prise en compte de l'atténuation de dalle inter-étages (`slab_attenuation_db`), portails d'escalier (`stairs`) et bascule **2D / 3D isométrique** directement sur la carte.
- **Édition interactive directe sur la carte (`echomap-card.js`)** :
  - En mode **Éditer** (vue 2D), glissez-déposez les pièces pour les repositionner, redimensionnez-les via la poignée d'angle, placez librement chaque prise/nœud et réaffectez l'étage des pièces ou des prises (surcharge prioritaire persistée dans `/data/layout_overrides.json` via `echomap/save_layout`).
- **Attribution temps réel capteur ↔ personne** :
  - Chaque cible suivie expose `detected_by` (liste des capteurs ayant contribué à la détection), `primary_sensor`, ainsi que l'attribut `detections_by_sensor`, matérialisés sur la carte par des liaisons visuelles et infobulles.
- **Recalibration manuelle & automatique** :
  - **Manuelle** : pressez le bouton Home Assistant **EchoMap Recalibrate**, qui déclenche `POST http://127.0.0.1:8765/calibrate`.
  - **Automatique** : recalibration silencieuse lorsque toutes les entités `person.*` passent à `not_home`, recalibration nocturne en période calme, et masquage temporaire des perturbateurs (`fan.*`, `climate.*`).

---

## Installation Home Assistant (sans HACS)

### 1. Ajouter le dépôt d'Add-on
1. Ouvrez **Paramètres → Modules complémentaires → Boutique des modules complémentaires**.
2. Cliquez sur le menu **⋮** (en haut à droite) → **Dépôts**.
3. Ajoutez l'URL officielle du dépôt :
   ```text
   https://github.com/lycosasupositwar/echomap
   ```

### 2. Installer et démarrer l'Add-on `EchoMap Engine`
1. Recherchez **EchoMap Engine** dans la boutique et cliquez sur **Installer**.
2. Dans l'onglet **Configuration**, choisissez `mode: demo` pour tester immédiatement ou `mode: live` pour exploiter vos capteurs réels.
3. Démarrez l'Add-on **EchoMap Engine**, puis **redémarrez Home Assistant** la première fois pour charger `/config/custom_components/echomap/`.

### 3. Ajouter l'intégration `EchoMap`
1. Ouvrez **Paramètres → Appareils et services → Ajouter une intégration**.
2. Recherchez **EchoMap**.
3. Validez l'URL par défaut du moteur :
   ```text
   http://127.0.0.1:8765
   ```
   *(Endpoints disponibles : `GET /health`, `GET /snapshot`, `POST /ingest`, `POST /layout`, `POST /calibrate`).*

### 4. Ajouter la carte Lovelace
Aucune ressource Lovelace manuelle n'est requise. Ajoutez une carte manuelle sur votre tableau de bord :

```yaml
type: custom:echomap-card
title: Plan Radio EchoMap
```

---

## Configuration de l'Add-on (`echomap_engine`)

| Option | Valeur par défaut | Description |
| :--- | :--- | :--- |
| `mode` | `demo` | Mode de fonctionnement : `demo` (scénario simulé 3 étages avec escaliers et 2 cibles ; rétrocompatible avec l'ancienne clé `demo_mode`) ou `live` (ingestion temps réel depuis Home Assistant). |
| `port` | `8765` | Port HTTP d'écoute du moteur (`1024`–`65535`). |
| `zigbee_source` | `auto` | Source topologique Zigbee : `auto`, `zha`, `zigbee2mqtt` ou `none`. |
| `z2m_base_topic` | `zigbee2mqtt` | Topic MQTT racine de Zigbee2MQTT (`<base>/bridge/request/networkmap` et `response/networkmap`). |
| `lqi_poll_interval_seconds` | `900` | Intervalle minimal entre deux rafraîchissements de carte réseau LQI (`60`–`86400` s). |
| `update_hz` | `2.0` | Fréquence de mise à jour du filtre particulaire (`0.5`–`10.0` Hz). |
| `particle_count` | `200` | Nombre de particules par cible suivie (`50`–`1000`). |
| `log_level` | `info` | Niveau de journalisation (`debug`, `info`, `warning`, `error`). |

---

## Matériel ESP32 compatible & flashage ESPHome (`csi_ftm_node`)

Le composant externe [`esphome/components/csi_ftm_node`](esphome/components/csi_ftm_node/__init__.py) fonctionne exclusivement sous framework **ESP-IDF** (avec `power_save_mode: none`).

### Tableau de compatibilité matériel

| Carte / SoC | Wi-Fi CSI | IEEE 802.11mc FTM | Statut pour `csi_ftm_node` | Notes & recommandations |
| :--- | :---: | :---: | :--- | :--- |
| **ESP32-S3 DevKitC-1** | Oui | Oui | **Compatible (Meilleur choix)** | Double cœur 240 MHz, antenne PCB `WROOM-1`, excellente marge CPU pour la FFT/Goertzel CSI + FTM. |
| **ESP32-C6 DevKitC-1 / Mini** | Oui | Oui | **Compatible** | Wi-Fi 6 (2,4 GHz) dédié ; ne pas activer de Bluetooth Proxy ni de stack Zigbee sur cette même puce pour éviter toute contention radio. |
| **ESP32-S2 Mini** (`lolin_s2_mini`) | Oui | Oui | **Compatible (Économique)** | Sans Bluetooth ; 1er flash USB natif en maintenant `0` (BOOT) + appui court sur `RST`. |
| **ESP32 classique** (`WROOM-32`) | Oui | **Non** | **Non recommandé / Incompatible FTM** | Gère le CSI basique mais ne supporte pas matériellement la mesure de distance IEEE 802.11mc FTM. |
| **ESP32-H2** (SuperMini / DevKit) | **Non** | **Non** | **Incompatible `csi_ftm_node`** | Aucune radio Wi-Fi (uniquement IEEE 802.15.4 Zigbee/Thread + BLE). Réutilisable uniquement comme **routeur Zigbee classique** sous Zigbee2MQTT pour densifier le maillage LQI. |

### Configurations ESPHome prêtes à flasher (`esphome/examples/`)

- **ESP32-S3 DevKitC-1 (recommandé)** : [esphome/examples/echomap-esp32-s3.yaml](esphome/examples/echomap-esp32-s3.yaml)
- **ESP32-C6 DevKitC-1 / Mini** : [esphome/examples/echomap-esp32-c6.yaml](esphome/examples/echomap-esp32-c6.yaml)
- **LOLIN / Wemos ESP32-S2 Mini** : [esphome/examples/echomap-esp32-s2-mini.yaml](esphome/examples/echomap-esp32-s2-mini.yaml)
- **Modèle de secrets** : [esphome/examples/secrets.yaml.example](esphome/examples/secrets.yaml.example)

### Gestion des secrets ESPHome (`secrets.yaml`)

Les configurations d'exemple dans `esphome/examples/` utilisent des références `!secret` afin de ne jamais stocker vos mots de passe en clair dans les fichiers YAML des nœuds.

1. **Ouvrir ou créer `secrets.yaml`** :
   - **Depuis le tableau de bord ESPHome (Home Assistant)** : cliquez sur le bouton **SECRETS** en haut à droite (qui édite directement `/config/esphome/secrets.yaml`).
   - **En ligne de commande / éditeur de fichiers** : copiez [esphome/examples/secrets.yaml.example](esphome/examples/secrets.yaml.example) vers `/config/esphome/secrets.yaml`.
2. **Renseigner les 4 clés attendues** :
   ```yaml
   wifi_ssid: "MonReseauWiFi"
   wifi_password: "MotDePasseWiFiTresSecurise"
   api_encryption_key: "COLLER_VOTRE_CLE_BASE64_32_OCTETS_ICI="
   ota_password: "MotDePasseOTAEchoMap"
   ```
3. **Générer une clé `api_encryption_key` valide (32 octets en base64)** :
   - Automatique lors de la création d'un appareil dans le tableau de bord ESPHome, ou via terminal :
     ```bash
     openssl rand -base64 32
     ```
     *(ou avec Python : `python3 -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"`)*
4. **Bonnes pratiques** :
   - Ne versionnez jamais `secrets.yaml` dans un dépôt Git (gardez uniquement `secrets.yaml.example`).
   - Un même fichier `/config/esphome/secrets.yaml` est partagé par tous vos nœuds ESP32 EchoMap ; si vous préférez une clé API distincte par nœud, créez des clés dédiées (ex. `api_encryption_key_salon`, `api_encryption_key_etage`) et référencez-les dans chaque YAML.
   - Si vous utilisez déjà d'autres noms de clés dans votre `secrets.yaml` existant, adaptez simplement les lignes `!secret ...` dans la copie de votre YAML de nœud.

### Mode ESP32 ↔ ESP32 direct (CSI + FTM sans la box)

Pour éviter de dépendre de la box Wi-Fi (qui ne supporte généralement pas IEEE 802.11mc FTM), `csi_ftm_node` propose un mode pair-à-pair direct entre vos ESP32 tout en gardant la connexion STA vers Home Assistant :

- **`ftm_responder: true`** : **crée automatiquement le SoftAP** (`WIFI_MODE_APSTA`, caché, `max_connection: 0`, `ftm_responder = true`) sur le même canal Wi-Fi que votre box — aucun bloc `ap:` manuel n'est nécessaire sous `wifi:`. Ajoutez simplement `CONFIG_ESP_WIFI_SOFTAP_SUPPORT: "y"` dans `sdkconfig_options`.
- **`responder_ssid`** : nom interne du SoftAP caché de cette carte (ex. `"echomap-salon"`), différent sur chaque ESP32.
- **`peer_only: true`** + **`peer_macs: [...]`** : active l'écoute directe et **filtre le CSI + le FTM uniquement sur les adresses MAC SoftAP des autres ESP32 pairs** (les paquets de la box sont ignorés).

#### Mise en place des SoftAP entre 2+ ESP32 (en 3 étapes)
1. **1er flash (USB)** : activez `ftm_responder: true` et un `responder_ssid` unique sur chaque ESP32 (avec `CONFIG_ESP_WIFI_SOFTAP_SUPPORT: "y"` dans `sdkconfig_options`).
2. **Récupérer chaque SoftAP MAC** : ouvrez les **Logs** de chaque ESP32 dans ESPHome et relevez la ligne affichée dès la connexion Wi-Fi :
   ```text
   [I][csi_ftm_node]: FTM Responder SoftAP active on ch 6 (MAC AA:BB:CC:DD:EE:01)
   ```
   *(Attention : la **SoftAP MAC** est généralement égale à la STA MAC + 1 sur le dernier octet ; utilisez bien celle affichée par `csi_ftm_node`.)*
3. **Croiser les adresses (`peer_macs`) et flasher en OTA** : mettez la SoftAP MAC de l'ESP32 #2 dans `peer_macs:` de l'ESP32 #1 (et inversement), activez `peer_only: true` et `ftm_enabled: true`, puis mettez à jour en OTA.

```yaml
esp32:
  framework:
    type: esp-idf
    sdkconfig_options:
      CONFIG_ESP_WIFI_CSI_ENABLED: "y"
      CONFIG_ESP_WIFI_FTM_ENABLE: "y"
      CONFIG_ESP_WIFI_FTM_INITIATOR_SUPPORT: "y"
      CONFIG_ESP_WIFI_FTM_RESPONDER_SUPPORT: "y"
      CONFIG_ESP_WIFI_SOFTAP_SUPPORT: "y"

csi_ftm_node:
  update_interval: 500ms
  sample_window_size: 32
  ftm_responder: true            # Crée automatiquement le SoftAP FTM Responder sur le canal de la box
  responder_ssid: "echomap-salon"
  peer_only: true                # Ignore les trames de la box, ne garde que les ESP32 ci-dessous
  ftm_enabled: true              # Mesure FTM en round-robin vers les pairs listés
  peer_macs:
    - "AA:BB:CC:DD:EE:02"        # SoftAP MAC de l'ESP32 pair #2 (relevée dans ses logs)
  variance_sensor:
    name: "${room_name} CSI Variance"
  low_freq_energy_sensor:
    name: "${room_name} CSI Respiration"
  ftm_distance_sensor:
    name: "${room_name} FTM Distance"
```

### Flasher un nœud en 3 étapes

1. Vérifiez que votre `/config/esphome/secrets.yaml` contient bien `wifi_ssid`, `wifi_password`, `api_encryption_key` et `ota_password` (voir la section ci-dessus).
2. Copiez le fichier YAML correspondant à votre carte (ex. [esphome/examples/echomap-esp32-s3.yaml](esphome/examples/echomap-esp32-s3.yaml)), adaptez les `substitutions:` (`node_name`, `friendly_name`, `room_name`) pour la pièce cible (le composant `csi_ftm_node` est chargé automatiquement depuis `github://lycosasupositwar/echomap@main`).
3. Compilez et flashez le nœud en USB depuis le tableau de bord ESPHome (ou `esphome run echomap-esp32-s3.yaml`), puis assignez l'appareil ESPHome créé à sa pièce dans Home Assistant.

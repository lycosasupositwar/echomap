"""ESPHome external component for EchoMap Wi-Fi CSI + IEEE 802.11mc FTM nodes."""

from __future__ import annotations

import esphome.codegen as cg
from esphome.components import sensor
import esphome.config_validation as cv
from esphome.const import (
    CONF_ID,
    STATE_CLASS_MEASUREMENT,
    UNIT_METER,
)

DEPENDENCIES = ["wifi"]
AUTO_LOAD = ["sensor"]
CODEOWNERS = ["@echomap"]

CONF_SAMPLE_WINDOW_SIZE = "sample_window_size"
CONF_FTM_ENABLED = "ftm_enabled"
CONF_FTM_RESPONDER = "ftm_responder"
CONF_RESPONDER_SSID = "responder_ssid"
CONF_PEER_ONLY = "peer_only"
CONF_PEER_MACS = "peer_macs"
CONF_PEER_CHANNEL = "peer_channel"
CONF_FTM_PEER_MAC = "ftm_peer_mac"
CONF_FTM_FRAME_COUNT = "ftm_frame_count"
CONF_FTM_BURST_PERIOD = "ftm_burst_period"
CONF_VARIANCE_SENSOR = "variance_sensor"
CONF_LOW_FREQ_ENERGY_SENSOR = "low_freq_energy_sensor"
CONF_FTM_DISTANCE_SENSOR = "ftm_distance_sensor"

csi_ftm_node_ns = cg.esphome_ns.namespace("csi_ftm_node")
CsiFtmNode = csi_ftm_node_ns.class_("CsiFtmNode", cg.PollingComponent)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(CsiFtmNode),
        cv.Optional(CONF_SAMPLE_WINDOW_SIZE, default=128): cv.int_range(
            min=16, max=1024
        ),
        cv.Optional(CONF_FTM_ENABLED, default=False): cv.boolean,
        cv.Optional(CONF_FTM_RESPONDER, default=False): cv.boolean,
        cv.Optional(CONF_RESPONDER_SSID, default="echomap-peer"): cv.string_strict,
        cv.Optional(CONF_PEER_ONLY, default=False): cv.boolean,
        cv.Optional(CONF_PEER_MACS, default=[]): cv.ensure_list(cv.mac_address),
        cv.Optional(CONF_PEER_CHANNEL, default=0): cv.int_range(min=0, max=13),
        cv.Optional(CONF_FTM_PEER_MAC): cv.mac_address,
        cv.Optional(CONF_FTM_FRAME_COUNT, default=16): cv.one_of(
            0, 8, 16, 24, 32, 64, int=True
        ),
        cv.Optional(CONF_FTM_BURST_PERIOD, default=2): cv.int_range(min=0, max=255),
        cv.Optional(CONF_VARIANCE_SENSOR): sensor.sensor_schema(
            accuracy_decimals=4,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
        cv.Optional(CONF_LOW_FREQ_ENERGY_SENSOR): sensor.sensor_schema(
            accuracy_decimals=4,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
        cv.Optional(CONF_FTM_DISTANCE_SENSOR): sensor.sensor_schema(
            unit_of_measurement=UNIT_METER,
            accuracy_decimals=3,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
    }
).extend(cv.polling_component_schema("500ms"))


async def to_code(config):
    """Generate C++ initialization code for the CsiFtmNode component."""
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)

    cg.add(var.set_sample_window_size(config[CONF_SAMPLE_WINDOW_SIZE]))
    cg.add(var.set_ftm_enabled(config[CONF_FTM_ENABLED]))
    cg.add(var.set_ftm_responder(config[CONF_FTM_RESPONDER]))
    cg.add(var.set_responder_ssid(config[CONF_RESPONDER_SSID]))
    cg.add(var.set_peer_only(config[CONF_PEER_ONLY]))
    cg.add(var.set_peer_channel(config[CONF_PEER_CHANNEL]))
    cg.add(var.set_ftm_frame_count(config[CONF_FTM_FRAME_COUNT]))
    cg.add(var.set_ftm_burst_period(config[CONF_FTM_BURST_PERIOD]))

    for peer_mac in config[CONF_PEER_MACS]:
        cg.add(var.add_peer_mac(list(peer_mac.parts)))

    if CONF_FTM_PEER_MAC in config:
        mac = config[CONF_FTM_PEER_MAC]
        cg.add(var.set_ftm_peer_mac(list(mac.parts)))

    if CONF_VARIANCE_SENSOR in config:
        sens = await sensor.new_sensor(config[CONF_VARIANCE_SENSOR])
        cg.add(var.set_variance_sensor(sens))

    if CONF_LOW_FREQ_ENERGY_SENSOR in config:
        sens = await sensor.new_sensor(config[CONF_LOW_FREQ_ENERGY_SENSOR])
        cg.add(var.set_low_freq_energy_sensor(sens))

    if CONF_FTM_DISTANCE_SENSOR in config:
        sens = await sensor.new_sensor(config[CONF_FTM_DISTANCE_SENSOR])
        cg.add(var.set_ftm_distance_sensor(sens))

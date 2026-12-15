#pragma once

#include <array>
#include <cstdint>
#include <vector>

#include "esphome/components/sensor/sensor.h"
#include "esphome/core/component.h"

#ifdef USE_ESP_IDF
#include "esp_event.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/portmacro.h"
#endif

namespace esphome {
namespace csi_ftm_node {

struct CsiSample {
  float amplitude;
  uint32_t timestamp_ms;
};

class CsiFtmNode : public PollingComponent {
 public:
  void setup() override;
  void update() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI; }

  void set_sample_window_size(std::size_t size) { this->sample_window_size_ = size; }
  void set_ftm_enabled(bool enabled) { this->ftm_enabled_ = enabled; }
  void set_ftm_frame_count(uint8_t count) { this->ftm_frame_count_ = count; }
  void set_ftm_burst_period(uint16_t period) { this->ftm_burst_period_ = period; }
  void set_ftm_peer_mac(const std::array<uint8_t, 6> &mac) {
    this->ftm_peer_mac_ = mac;
    this->has_ftm_peer_mac_ = true;
  }

  void set_variance_sensor(sensor::Sensor *sens) { this->variance_sensor_ = sens; }
  void set_low_freq_energy_sensor(sensor::Sensor *sens) {
    this->low_freq_energy_sensor_ = sens;
  }
  void set_ftm_distance_sensor(sensor::Sensor *sens) {
    this->ftm_distance_sensor_ = sens;
  }

  float get_last_variance() const { return this->last_variance_; }
  float get_last_low_freq_energy() const { return this->last_low_freq_energy_; }
  float get_last_ftm_distance_m() const { return this->last_ftm_distance_m_; }

 protected:
  float compute_sliding_variance(const std::vector<CsiSample> &samples) const;
  float compute_low_freq_energy(const std::vector<CsiSample> &samples) const;

#ifdef USE_ESP_IDF
  static void IRAM_ATTR wifi_csi_rx_cb(void *ctx, wifi_csi_info_t *info);
  void handle_csi_packet(const wifi_csi_info_t *info);

#ifdef CONFIG_ESP_WIFI_FTM_ENABLE
  static void wifi_ftm_event_handler(void *arg, esp_event_base_t event_base,
                                     int32_t event_id, void *event_data);
  void trigger_ftm_session();
#endif
#endif

  std::size_t sample_window_size_{128};
  bool ftm_enabled_{false};
  bool has_ftm_peer_mac_{false};
  std::array<uint8_t, 6> ftm_peer_mac_{};
  uint8_t ftm_frame_count_{16};
  uint16_t ftm_burst_period_{2};

  sensor::Sensor *variance_sensor_{nullptr};
  sensor::Sensor *low_freq_energy_sensor_{nullptr};
  sensor::Sensor *ftm_distance_sensor_{nullptr};

  std::vector<CsiSample> ring_buffer_{};
  std::size_t write_index_{0};
  std::size_t sample_count_{0};

  float last_variance_{0.0f};
  float last_low_freq_energy_{0.0f};
  float last_ftm_distance_m_{-1.0f};
  bool csi_initialized_{false};

#ifdef USE_ESP_IDF
  portMUX_TYPE buffer_mux_ = portMUX_INITIALIZER_UNLOCKED;
#endif
};

}  // namespace csi_ftm_node
}  // namespace esphome

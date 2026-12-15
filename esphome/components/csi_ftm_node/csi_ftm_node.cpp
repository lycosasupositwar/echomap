#include "csi_ftm_node.h"

#include <cmath>
#include <cstring>

#include "esphome/core/hal.h"
#include "esphome/core/log.h"

#ifdef USE_ESP_IDF
#include "esp_err.h"
#endif

namespace esphome {
namespace csi_ftm_node {

static const char *const TAG = "csi_ftm_node";
static constexpr float kPi = 3.14159265358979323846f;
static constexpr float kLowFreqMinHz = 0.15f;
static constexpr float kLowFreqMaxHz = 0.40f;

void CsiFtmNode::setup() {
  this->ring_buffer_.assign(this->sample_window_size_, CsiSample{0.0f, 0});
  this->write_index_ = 0;
  this->sample_count_ = 0;

#ifdef USE_ESP_IDF
  wifi_csi_config_t csi_config{};
  csi_config.lltf_en = true;
  csi_config.htltf_en = true;
  csi_config.stbc_htltf2_en = true;
  csi_config.ltf_merge_en = true;
  csi_config.channel_filter_en = true;
  csi_config.manu_scale = false;
  csi_config.shift = false;

  esp_err_t err = esp_wifi_set_csi_config(&csi_config);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "esp_wifi_set_csi_config failed: %s", esp_err_to_name(err));
    this->mark_failed();
    return;
  }

  err = esp_wifi_set_csi_rx_cb(&CsiFtmNode::wifi_csi_rx_cb, this);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "esp_wifi_set_csi_rx_cb failed: %s", esp_err_to_name(err));
    this->mark_failed();
    return;
  }

  err = esp_wifi_set_csi(true);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "esp_wifi_set_csi(true) failed: %s", esp_err_to_name(err));
    this->mark_failed();
    return;
  }
  this->csi_initialized_ = true;

#ifdef CONFIG_ESP_WIFI_FTM_ENABLE
  if (this->ftm_enabled_) {
    esp_err_t evt_err = esp_event_handler_instance_register(
        WIFI_EVENT, WIFI_EVENT_FTM_REPORT, &CsiFtmNode::wifi_ftm_event_handler,
        this, nullptr);
    if (evt_err != ESP_OK) {
      ESP_LOGW(TAG, "Failed to register FTM report handler: %s",
               esp_err_to_name(evt_err));
    }
  }
#else
  if (this->ftm_enabled_) {
    ESP_LOGW(TAG,
             "FTM requested but CONFIG_ESP_WIFI_FTM_ENABLE is not enabled for "
             "this target.");
  }
#endif
#else
  ESP_LOGW(TAG, "csi_ftm_node requires ESP-IDF (ESP32 / ESP32-S3 / ESP32-C6).");
#endif
}

void CsiFtmNode::update() {
  std::vector<CsiSample> window;

#ifdef USE_ESP_IDF
  portENTER_CRITICAL(&this->buffer_mux_);
#endif
  const std::size_t count = this->sample_count_;
  if (count > 0) {
    window.reserve(count);
    const std::size_t start =
        (count < this->sample_window_size_) ? 0 : this->write_index_;
    for (std::size_t i = 0; i < count; ++i) {
      const std::size_t idx = (start + i) % this->sample_window_size_;
      window.push_back(this->ring_buffer_[idx]);
    }
  }
#ifdef USE_ESP_IDF
  portEXIT_CRITICAL(&this->buffer_mux_);
#endif

  if (window.size() >= 2) {
    this->last_variance_ = this->compute_sliding_variance(window);
    this->last_low_freq_energy_ = this->compute_low_freq_energy(window);

    if (this->variance_sensor_ != nullptr) {
      this->variance_sensor_->publish_state(this->last_variance_);
    }
    if (this->low_freq_energy_sensor_ != nullptr) {
      this->low_freq_energy_sensor_->publish_state(this->last_low_freq_energy_);
    }
  }

#if defined(USE_ESP_IDF) && defined(CONFIG_ESP_WIFI_FTM_ENABLE)
  if (this->ftm_enabled_ && this->has_ftm_peer_mac_) {
    this->trigger_ftm_session();
  }
#endif
}

void CsiFtmNode::dump_config() {
  ESP_LOGCONFIG(TAG, "EchoMap CSI/FTM Node:");
  ESP_LOGCONFIG(TAG, "  Sample Window Size: %u",
                static_cast<unsigned>(this->sample_window_size_));
  ESP_LOGCONFIG(TAG, "  CSI Initialized: %s",
                this->csi_initialized_ ? "YES" : "NO");
  ESP_LOGCONFIG(TAG, "  FTM Enabled: %s", this->ftm_enabled_ ? "YES" : "NO");
}

float CsiFtmNode::compute_sliding_variance(
    const std::vector<CsiSample> &samples) const {
  if (samples.size() < 2) {
    return 0.0f;
  }
  double mean = 0.0;
  for (const auto &s : samples) {
    mean += static_cast<double>(s.amplitude);
  }
  mean /= static_cast<double>(samples.size());

  double accum = 0.0;
  for (const auto &s : samples) {
    const double diff = static_cast<double>(s.amplitude) - mean;
    accum += diff * diff;
  }
  return static_cast<float>(accum / static_cast<double>(samples.size()));
}

float CsiFtmNode::compute_low_freq_energy(
    const std::vector<CsiSample> &samples) const {
  const std::size_t n = samples.size();
  if (n < 4) {
    return 0.0f;
  }

  const uint32_t dt_ms = samples.back().timestamp_ms - samples.front().timestamp_ms;
  if (dt_ms == 0) {
    return 0.0f;
  }
  const float duration_s = static_cast<float>(dt_ms) / 1000.0f;
  const float fs = static_cast<float>(n - 1) / duration_s;
  if (fs <= 2.0f * kLowFreqMaxHz) {
    return 0.0f;
  }

  // Remove DC offset before spectral estimation of 0.15 - 0.40 Hz respiration band.
  double mean = 0.0;
  for (const auto &s : samples) {
    mean += static_cast<double>(s.amplitude);
  }
  mean /= static_cast<double>(n);

  // Evaluate Goertzel power across 5 evenly spaced bins in [0.15, 0.40] Hz.
  static constexpr int kNumBins = 5;
  double total_energy = 0.0;
  for (int b = 0; b < kNumBins; ++b) {
    const float freq = kLowFreqMinHz +
                       (kLowFreqMaxHz - kLowFreqMinHz) *
                           (static_cast<float>(b) / static_cast<float>(kNumBins - 1));
    const double omega = (2.0 * static_cast<double>(kPi) * freq) / fs;
    const double coeff = 2.0 * std::cos(omega);

    double q0 = 0.0;
    double q1 = 0.0;
    double q2 = 0.0;
    for (const auto &s : samples) {
      const double x = static_cast<double>(s.amplitude) - mean;
      q0 = coeff * q1 - q2 + x;
      q2 = q1;
      q1 = q0;
    }
    const double power = (q1 * q1 + q2 * q2 - q1 * q2 * coeff) /
                         static_cast<double>(n * n);
    total_energy += power;
  }
  return static_cast<float>(total_energy / static_cast<double>(kNumBins));
}

#ifdef USE_ESP_IDF
void IRAM_ATTR CsiFtmNode::wifi_csi_rx_cb(void *ctx, wifi_csi_info_t *info) {
  auto *self = static_cast<CsiFtmNode *>(ctx);
  if (self != nullptr && info != nullptr) {
    self->handle_csi_packet(info);
  }
}

void CsiFtmNode::handle_csi_packet(const wifi_csi_info_t *info) {
  if (info->buf == nullptr || info->len < 2) {
    return;
  }

  const std::size_t pair_count = static_cast<std::size_t>(info->len) / 2;
  float amplitude_sum = 0.0f;
  for (std::size_t i = 0; i < pair_count; ++i) {
    const float imag = static_cast<float>(info->buf[2 * i]);
    const float real = static_cast<float>(info->buf[2 * i + 1]);
    amplitude_sum += std::sqrt(real * real + imag * imag);
  }

  const float mean_amp = amplitude_sum / static_cast<float>(pair_count);
  const uint32_t now_ms = millis();

  portENTER_CRITICAL_ISR(&this->buffer_mux_);
  if (!this->ring_buffer_.empty()) {
    this->ring_buffer_[this->write_index_] = CsiSample{mean_amp, now_ms};
    this->write_index_ = (this->write_index_ + 1) % this->sample_window_size_;
    if (this->sample_count_ < this->sample_window_size_) {
      ++this->sample_count_;
    }
  }
  portEXIT_CRITICAL_ISR(&this->buffer_mux_);
}

#ifdef CONFIG_ESP_WIFI_FTM_ENABLE
void CsiFtmNode::trigger_ftm_session() {
  wifi_ftm_initiator_cfg_t ftm_cfg{};
  std::memcpy(ftm_cfg.resp_mac, this->ftm_peer_mac_.data(), 6);
  ftm_cfg.channel = 0;
  ftm_cfg.frm_count = this->ftm_frame_count_;
  ftm_cfg.burst_period = this->ftm_burst_period_;
  ftm_cfg.use_get_report_api = false;

  const esp_err_t err = esp_wifi_ftm_initiate_session(&ftm_cfg);
  if (err != ESP_OK && err != ESP_ERR_WIFI_STATE) {
    ESP_LOGD(TAG, "esp_wifi_ftm_initiate_session returned %s",
             esp_err_to_name(err));
  }
}

void CsiFtmNode::wifi_ftm_event_handler(void *arg, esp_event_base_t event_base,
                                         int32_t event_id, void *event_data) {
  if (event_base != WIFI_EVENT || event_id != WIFI_EVENT_FTM_REPORT ||
      event_data == nullptr || arg == nullptr) {
    return;
  }

  auto *self = static_cast<CsiFtmNode *>(arg);
  const auto *report = static_cast<const wifi_event_ftm_report_t *>(event_data);
  if (report->status == FTM_STATUS_SUCCESS && report->dist_est > 0) {
    // ESP-IDF reports dist_est in centimeters.
    const float distance_m = static_cast<float>(report->dist_est) / 100.0f;
    self->last_ftm_distance_m_ = distance_m;
    if (self->ftm_distance_sensor_ != nullptr) {
      self->ftm_distance_sensor_->publish_state(distance_m);
    }
  }
}
#endif
#endif

}  // namespace csi_ftm_node
}  // namespace esphome

#include "ota.h"

#include <atomic>
#include <cstring>

#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "generated/config.h"

namespace ota {
namespace {

constexpr char kTag[] = "ota";
// A pending image must stay connected to the server this long before we keep it.
constexpr int kValidAfterServerUptimeS = 60;
// ...and must manage that within this long after boot, or we roll back.
constexpr int64_t kRollbackAfterUs = 15LL * 60 * 1'000'000;

StatusCallback gStatus = nullptr;
std::atomic<bool> gRunning{false};
std::string gUrl;
std::string gVersion;
int gSize = 0;

void Report(const char* status, const char* detail = nullptr, int progress = -1) {
  ESP_LOGI(kTag, "%s %s %s", status, gVersion.c_str(), detail ? detail : "");
  if (gStatus) { gStatus(status, gVersion.c_str(), detail, progress); }
}

esp_err_t AddAuth(esp_http_client_handle_t client) {
  return esp_http_client_set_header(client, "Authorization", "Bearer " TYLO_DEVICE_TOKEN);
}

void Task(void*) {
  esp_http_client_config_t http = {};
  http.url = gUrl.c_str();
  http.crt_bundle_attach = esp_crt_bundle_attach;
  http.timeout_ms = 20000;
  http.keep_alive_enable = true;
  http.buffer_size_tx = 1024;  // Room for the Authorization header.
  esp_https_ota_config_t cfg = {};
  cfg.http_config = &http;
  cfg.http_client_init_cb = &AddAuth;

  esp_https_ota_handle_t handle = nullptr;
  esp_app_desc_t desc;
  esp_err_t err = esp_https_ota_begin(&cfg, &handle);
  if (err != ESP_OK) {
    Report("failed", esp_err_to_name(err));
    goto done;
  }
  err = esp_https_ota_get_img_desc(handle, &desc);
  if (err != ESP_OK) {
    Report("failed", "cannot read image header");
    esp_https_ota_abort(handle);
    goto done;
  }
  if (strncmp(desc.version, gVersion.c_str(), sizeof(desc.version)) != 0) {
    Report("failed", "image version does not match");
    esp_https_ota_abort(handle);
    goto done;
  }
  {
    int last_pct = -1;
    int64_t last_report = 0;
    while ((err = esp_https_ota_perform(handle)) == ESP_ERR_HTTPS_OTA_IN_PROGRESS) {
      int total = gSize > 0 ? gSize : esp_https_ota_get_image_size(handle);
      int pct = total > 0 ? esp_https_ota_get_image_len_read(handle) * 100 / total : 0;
      int64_t now = esp_timer_get_time();
      if (pct != last_pct && now - last_report > 2'000'000) {
        Report("downloading", nullptr, pct);
        last_pct = pct;
        last_report = now;
      }
    }
  }
  if (err != ESP_OK || !esp_https_ota_is_complete_data_received(handle)) {
    Report("failed", err != ESP_OK ? esp_err_to_name(err) : "incomplete download");
    esp_https_ota_abort(handle);
    goto done;
  }
  err = esp_https_ota_finish(handle);
  if (err != ESP_OK) {
    Report("failed", err == ESP_ERR_OTA_VALIDATE_FAILED ? "image is corrupt" : esp_err_to_name(err));
    goto done;
  }
  Report("rebooting");
  vTaskDelay(pdMS_TO_TICKS(1000));  // Let the status message go out.
  esp_restart();

done:
  gRunning = false;
  vTaskDelete(nullptr);
}

}  // namespace

void SetStatusCallback(StatusCallback cb) { gStatus = cb; }

void Start(const std::string& url, const std::string& version, int size) {
  if (gRunning.exchange(true)) {
    if (gStatus) { gStatus("failed", version.c_str(), "an update is already running", -1); }
    return;
  }
  gUrl = url;
  gVersion = version;
  gSize = size;
  Report("starting");
  xTaskCreate(&Task, "ota", 8192, nullptr, 4, nullptr);
}

void CheckPendingImage(int server_uptime_s) {
  static bool checked = false;
  static bool pending = false;
  if (!checked) {
    checked = true;
    esp_ota_img_states_t state;
    pending = esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
              state == ESP_OTA_IMG_PENDING_VERIFY;
    if (pending) { ESP_LOGW(kTag, "running a new image; it must reach the server to be kept"); }
  }
  if (!pending) { return; }
  if (server_uptime_s >= kValidAfterServerUptimeS) {
    ESP_LOGI(kTag, "new image confirmed");
    esp_ota_mark_app_valid_cancel_rollback();
    pending = false;
  } else if (esp_timer_get_time() > kRollbackAfterUs) {
    ESP_LOGE(kTag, "new image never reached the server; rolling back");
    esp_ota_mark_app_invalid_rollback_and_reboot();
  }
}

}  // namespace ota

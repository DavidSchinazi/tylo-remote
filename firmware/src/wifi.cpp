#include "wifi.h"

#include <algorithm>
#include <cstring>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "generated/config.h"

namespace wifi {
namespace {

constexpr char kTag[] = "wifi";
constexpr size_t kNumNetworks = sizeof(kTyloWifiNetworks) / sizeof(kTyloWifiNetworks[0]);

volatile bool gConnected = false;
volatile bool gScanning = false;
TaskHandle_t gTask = nullptr;

void ConnectTo(const TyloWifiNetwork& net) {
  wifi_config_t cfg = {};
  strncpy(reinterpret_cast<char*>(cfg.sta.ssid), net.ssid, sizeof(cfg.sta.ssid));
  strncpy(reinterpret_cast<char*>(cfg.sta.password), net.password, sizeof(cfg.sta.password));
  cfg.sta.threshold.authmode = net.password[0] ? WIFI_AUTH_WPA_PSK : WIFI_AUTH_OPEN;
  cfg.sta.pmf_cfg.capable = true;
  cfg.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
  cfg.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
  ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &cfg));
  ESP_LOGI(kTag, "connecting to \"%s\"", net.ssid);
  esp_wifi_connect();
}

// Scans and returns the index of the strongest known network, or -1.
int PickNetwork() {
  if (kNumNetworks == 1) { return 0; }
  gScanning = true;
  wifi_scan_config_t scan = {};
  scan.show_hidden = true;
  esp_err_t err = esp_wifi_scan_start(&scan, /*block=*/true);
  gScanning = false;
  if (err != ESP_OK) {
    ESP_LOGW(kTag, "scan failed: %s", esp_err_to_name(err));
    return -1;
  }
  uint16_t count = 32;
  static wifi_ap_record_t records[32];
  esp_wifi_scan_get_ap_records(&count, records);
  int best = -1;
  int best_rssi = -1000;
  for (uint16_t i = 0; i < count; i++) {
    for (size_t n = 0; n < kNumNetworks; n++) {
      if (strcmp(reinterpret_cast<const char*>(records[i].ssid), kTyloWifiNetworks[n].ssid) == 0 &&
          records[i].rssi > best_rssi) {
        best = static_cast<int>(n);
        best_rssi = records[i].rssi;
      }
    }
  }
  ESP_LOGI(kTag, "scan found %u networks; best known: %s", count, best >= 0 ? kTyloWifiNetworks[best].ssid : "none");
  return best;
}

void Task(void*) {
  uint32_t backoff_ms = 1000;
  while (true) {
    if (!gConnected) {
      int n = PickNetwork();
      if (n >= 0) { ConnectTo(kTyloWifiNetworks[n]); }
      // Wait for the result (connected or disconnected event wakes us), at most 20 s.
      ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(20000));
      if (!gConnected) {
        vTaskDelay(pdMS_TO_TICKS(backoff_ms));
        backoff_ms = std::min<uint32_t>(backoff_ms * 2, 30000);
      }
    } else {
      backoff_ms = 1000;
      ulTaskNotifyTake(pdTRUE, portMAX_DELAY);  // Woken on disconnect.
    }
  }
}

void OnEvent(void*, esp_event_base_t base, int32_t id, void* data) {
  if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
    auto* ev = static_cast<wifi_event_sta_disconnected_t*>(data);
    if (gConnected || !gScanning) { ESP_LOGW(kTag, "disconnected (reason %d)", ev->reason); }
    gConnected = false;
    if (gTask) { xTaskNotifyGive(gTask); }
  } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
    auto* ev = static_cast<ip_event_got_ip_t*>(data);
    ESP_LOGI(kTag, "got IP " IPSTR, IP2STR(&ev->ip_info.ip));
    gConnected = true;
    if (gTask) { xTaskNotifyGive(gTask); }
  }
}

}  // namespace

void Start() {
  esp_netif_t* netif = esp_netif_create_default_wifi_sta();
  esp_netif_set_hostname(netif, "tylo-" TYLO_DEVICE_NAME);
  wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
  ESP_ERROR_CHECK(esp_wifi_init(&init));
  ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &OnEvent, nullptr));
  ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &OnEvent, nullptr));
  ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
  ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
  ESP_ERROR_CHECK(esp_wifi_start());
  // Modem sleep would add latency to UDP broadcasts from the panel; this device is mains powered.
  esp_wifi_set_ps(WIFI_PS_NONE);
  xTaskCreate(&Task, "wifi", 4096, nullptr, 5, &gTask);
}

bool IsConnected() { return gConnected; }

int8_t Rssi() {
  if (!gConnected) { return 0; }
  wifi_ap_record_t ap;
  return esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.rssi : 0;
}

}  // namespace wifi

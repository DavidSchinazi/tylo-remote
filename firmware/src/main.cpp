// tylo-remote bridge: connects a Tylö sauna panel on the local network to the tylo-remote server.

#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "generated/config.h"
#include "nvs_flash.h"
#include "status_led.h"
#include "uplink.h"
#include "wifi.h"

extern "C" void app_main() {
  ESP_LOGI("main", "tylo-remote %s, device \"%s\", server %s", esp_app_get_description()->version, TYLO_DEVICE_NAME,
           TYLO_WS_URL);

  esp_err_t err = nvs_flash_init();
  if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    ESP_ERROR_CHECK(nvs_flash_erase());
    err = nvs_flash_init();
  }
  ESP_ERROR_CHECK(err);
  ESP_ERROR_CHECK(esp_netif_init());
  ESP_ERROR_CHECK(esp_event_loop_create_default());

  status_led::Start();
  wifi::Start();
  // Starts the panel client too; the panel and server connections retry on their own forever.
  uplink::Start();
}

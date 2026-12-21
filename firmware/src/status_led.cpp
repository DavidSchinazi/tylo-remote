#include "status_led.h"

#include "driver/gpio.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "led_strip.h"
#include "ota.h"
#include "panel_client.h"
#include "uplink.h"
#include "wifi.h"

namespace status_led {
namespace {

constexpr char kTag[] = "led";
constexpr gpio_num_t kLedPin = GPIO_NUM_27;
constexpr gpio_num_t kButtonPin = GPIO_NUM_39;
constexpr int kNumLeds = 25;
// The ATOM Matrix gets hot and very bright at full power; stay low.
constexpr uint8_t kMax = 24;

struct Rgb {
  uint8_t r, g, b;
};
constexpr Rgb kOff = {0, 0, 0};
constexpr Rgb kBlue = {0, 0, kMax};
constexpr Rgb kYellow = {kMax, kMax * 2 / 3, 0};
constexpr Rgb kGreen = {0, kMax, 0};
constexpr Rgb kRed = {kMax, 0, 0};
constexpr Rgb kWhite = {kMax / 2, kMax / 2, kMax / 2};
constexpr Rgb kOrange = {kMax, kMax / 3, 0};
constexpr Rgb kDimOrange = {kMax / 4, kMax / 12, 0};

led_strip_handle_t gStrip = nullptr;

bool IsRing(int x, int y) { return x == 0 || y == 0 || x == 4 || y == 4; }
bool IsCorner(int x, int y) { return (x == 1 || x == 3) && (y == 1 || y == 3); }

void Task(void*) {
  int held_ms = 0;
  int tick = 0;
  while (true) {
    tylo::SaunaState state;
    panel::Status status;
    panel::Snapshot(&state, &status);

    Rgb centre = !wifi::IsConnected() ? kBlue : !uplink::IsConnected() ? kYellow : kGreen;
    Rgb corners = status.phase == panel::Phase::kConnected  ? kWhite
                  : status.phase == panel::Phase::kRejected ? kRed
                                                            : kOff;
    Rgb ring = kOff;
    if (state.mode == tylo::kStateOn) {
      ring = kOrange;
    } else if (state.mode == tylo::kStateStandby) {
      ring = kDimOrange;
    }
    // Blink the centre while not fully connected, so a glance tells "working" from "stuck".
    if (!uplink::IsConnected() && (tick / 5) % 2) { centre = kOff; }
    if (held_ms > 0) { ring = kRed; }

    for (int y = 0; y < 5; y++) {
      for (int x = 0; x < 5; x++) {
        Rgb c = x == 2 && y == 2 ? centre : IsCorner(x, y) ? corners : IsRing(x, y) ? ring : kOff;
        led_strip_set_pixel(gStrip, y * 5 + x, c.r, c.g, c.b);
      }
    }
    led_strip_refresh(gStrip);

    if (gpio_get_level(kButtonPin) == 0) {
      held_ms += 100;
      if (held_ms >= 5000) {
        ESP_LOGW(kTag, "button held: rebooting");
        esp_restart();
      }
    } else {
      held_ms = 0;
    }
    ota::CheckPendingImage(uplink::UptimeS());
    tick++;
    vTaskDelay(pdMS_TO_TICKS(100));
  }
}

}  // namespace

void Start() {
  led_strip_config_t strip = {};
  strip.strip_gpio_num = kLedPin;
  strip.max_leds = kNumLeds;
  strip.led_model = LED_MODEL_WS2812;
  led_strip_rmt_config_t rmt = {};
  rmt.resolution_hz = 10 * 1000 * 1000;
  ESP_ERROR_CHECK(led_strip_new_rmt_device(&strip, &rmt, &gStrip));
  led_strip_clear(gStrip);

  gpio_config_t button = {};
  button.pin_bit_mask = 1ULL << kButtonPin;
  button.mode = GPIO_MODE_INPUT;  // GPIO39 is input-only with an external pull-up on the ATOM.
  gpio_config(&button);

  xTaskCreate(&Task, "led", 4096, nullptr, 3, nullptr);
}

}  // namespace status_led

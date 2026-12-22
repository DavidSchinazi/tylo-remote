#include "uplink.h"

#include <cmath>
#include <cstring>
#include <mutex>
#include <string>

#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_crt_bundle.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_websocket_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "generated/config.h"
#include "ota.h"
#include "panel_client.h"
#include "status_led.h"
#include "wifi.h"

namespace uplink {
namespace {

constexpr char kTag[] = "uplink";
constexpr int64_t kHeartbeatUs = 60'000'000;
constexpr int64_t kCoalesceUs = 200'000;
// Last resort if we somehow stay cut off from the server with Wi-Fi up: reboot. That clears any
// stuck state, and after a bad update it also makes the bootloader roll back.
constexpr int64_t kRebootWithoutServerUs = 30LL * 60 * 1'000'000;

esp_websocket_client_handle_t gClient = nullptr;
volatile bool gConnected = false;
volatile int64_t gConnectedAt = 0;
volatile bool gNeedSnapshot = false;
// Whether anyone (a phone or the admin) is looking. The server says so with a "watch" message;
// until then, and whenever nobody is, the bridge sends no sauna state at all.
volatile bool gWatched = false;
std::mutex gSendMutex;
std::string gRxBuf;

void SendJson(cJSON* msg) {
  char* text = cJSON_PrintUnformatted(msg);
  cJSON_Delete(msg);
  if (!text) { return; }
  {
    std::lock_guard<std::mutex> lock(gSendMutex);
    if (gClient && esp_websocket_client_is_connected(gClient)) {
      if (esp_websocket_client_send_text(gClient, text, strlen(text), pdMS_TO_TICKS(5000)) < 0) {
        ESP_LOGW(kTag, "send failed");
      }
    }
  }
  cJSON_free(text);
}

cJSON* NewMessage(const char* type) {
  cJSON* msg = cJSON_CreateObject();
  cJSON_AddStringToObject(msg, "type", type);
  return msg;
}

// Adds a number rounded to one decimal, or null.
void AddTemp(cJSON* obj, const char* key, const std::optional<float>& v) {
  if (v) {
    // In double: a float like 21.7f would print as 21.700000762939453.
    cJSON_AddNumberToObject(obj, key, std::round(static_cast<double>(*v) * 10) / 10);
  } else {
    cJSON_AddNullToObject(obj, key);
  }
}

void AddUint(cJSON* obj, const char* key, const std::optional<uint32_t>& v) {
  if (v) {
    cJSON_AddNumberToObject(obj, key, *v);
  } else {
    cJSON_AddNullToObject(obj, key);
  }
}

void AddBool(cJSON* obj, const char* key, const std::optional<bool>& v) {
  if (v) {
    cJSON_AddBoolToObject(obj, key, *v);
  } else {
    cJSON_AddNullToObject(obj, key);
  }
}

void AddString(cJSON* obj, const char* key, const std::string& s) {
  if (s.empty()) {
    cJSON_AddNullToObject(obj, key);
  } else {
    cJSON_AddStringToObject(obj, key, s.c_str());
  }
}

// Same shape as python/tylo/state.py SaunaState.to_json().
cJSON* StateJson(const tylo::SaunaState& s) {
  cJSON* o = cJSON_CreateObject();
  AddString(o, "system_id", s.system_id);
  AddString(o, "name", s.name);
  if (s.mode) {
    cJSON_AddStringToObject(o, "mode", tylo::PanelStateName(*s.mode));
  } else {
    cJSON_AddNullToObject(o, "mode");
  }
  cJSON_AddStringToObject(o, "unit", s.fahrenheit ? "F" : "C");
  AddTemp(o, "t_cur", s.t_cur);
  AddTemp(o, "t_set", s.t_set);
  AddTemp(o, "t_min", s.t_min);
  AddTemp(o, "t_max", s.t_max);
  AddBool(o, "light", s.light);
  AddUint(o, "bath_time_min", s.bath_time_min);
  AddUint(o, "max_bath_time_min", s.max_bath_time_min);
  AddUint(o, "run_time_left_min", s.run_time_left_min);
  AddUint(o, "time_to_allowed_start_min", s.time_to_allowed_start_min);
  AddBool(o, "door_switch", s.door_switch);
  cJSON* favs = cJSON_AddArrayToObject(o, "favorites");
  for (const auto& fav : s.favorites) {
    if (!fav) { continue; }
    cJSON* f = cJSON_CreateObject();
    cJSON_AddNumberToObject(f, "index", fav->index);
    cJSON_AddStringToObject(f, "name", fav->name.c_str());
    AddTemp(f, "t_set", fav->t_set);
    AddUint(f, "bath_time_min", fav->bath_time_min);
    AddBool(f, "light", fav->light);
    cJSON_AddItemToArray(favs, f);
  }
  cJSON* cal = cJSON_AddArrayToObject(o, "calendar");
  // The server and UI sort by time; send in index order.
  for (const auto& [index, p] : s.calendar) {
    cJSON* c = cJSON_CreateObject();
    cJSON_AddNumberToObject(c, "index", index);
    if (p.time) {
      cJSON_AddNumberToObject(c, "time", static_cast<double>(*p.time));
    } else {
      cJSON_AddNullToObject(c, "time");
    }
    AddUint(c, "bath_time_min", p.bath_time_min);
    AddTemp(c, "t_set", p.t_set);
    cJSON_AddBoolToObject(c, "weekly", p.weekly);
    cJSON_AddBoolToObject(c, "ready_at", p.ready_at);
    cJSON_AddBoolToObject(c, "standby", p.standby);
    AddUint(c, "favorite", p.favorite);
    cJSON_AddItemToArray(cal, c);
  }
  cJSON* errs = cJSON_AddArrayToObject(o, "errors");
  for (const auto& [index, e] : s.errors) {
    if (e.acknowledged) { continue; }
    cJSON* j = cJSON_CreateObject();
    cJSON_AddNumberToObject(j, "index", index);
    AddUint(j, "code", e.code);
    cJSON_AddBoolToObject(j, "acknowledged", false);
    if (e.raise_time) {
      cJSON_AddNumberToObject(j, "raise_time", static_cast<double>(*e.raise_time));
    } else {
      cJSON_AddNullToObject(j, "raise_time");
    }
    cJSON_AddItemToArray(errs, j);
  }
  return o;
}

void SendSnapshot() {
  tylo::SaunaState state;
  panel::Status status;
  panel::Snapshot(&state, &status);
  cJSON* msg = NewMessage("state");
  cJSON_AddItemToObject(msg, "state", StateJson(state));
  cJSON* p = cJSON_AddObjectToObject(msg, "panel");
  cJSON_AddStringToObject(p, "phase", panel::PhaseName(status.phase));
  AddString(p, "panel_ip", status.ip);
  if (status.port) {
    cJSON_AddNumberToObject(p, "panel_port", status.port);
  } else {
    cJSON_AddNullToObject(p, "panel_port");
  }
  AddString(p, "last_reject", status.last_reject);
  cJSON_AddStringToObject(msg, "fw", esp_app_get_description()->version);
  cJSON_AddNumberToObject(msg, "rssi", wifi::Rssi());
  // Health: a slow leak or a reboot loop shows up here long before it becomes a problem.
  cJSON* sys = cJSON_AddObjectToObject(msg, "sys");
  cJSON_AddNumberToObject(sys, "uptime_s", static_cast<double>(esp_timer_get_time() / 1000000));
  cJSON_AddNumberToObject(sys, "heap_free", esp_get_free_heap_size());
  cJSON_AddNumberToObject(sys, "heap_min", esp_get_minimum_free_heap_size());
  cJSON_AddNumberToObject(sys, "reset_reason", esp_reset_reason());
  SendJson(msg);
}

void SendAck(const std::string& id, bool ok, const char* error) {
  cJSON* msg = NewMessage("ack");
  cJSON_AddStringToObject(msg, "id", id.c_str());
  cJSON_AddBoolToObject(msg, "ok", ok);
  if (error) {
    cJSON_AddStringToObject(msg, "error", error);
  } else {
    cJSON_AddNullToObject(msg, "error");
  }
  SendJson(msg);
}

void OnOtaStatus(const char* status, const char* version, const char* detail, int progress) {
  cJSON* msg = NewMessage("ota_status");
  cJSON_AddStringToObject(msg, "status", status);
  cJSON_AddStringToObject(msg, "version", version ? version : "");
  if (detail) { cJSON_AddStringToObject(msg, "detail", detail); }
  if (progress >= 0) { cJSON_AddNumberToObject(msg, "progress", progress); }
  SendJson(msg);
}

// The server sends ids as numbers or strings; keep them as strings here and echo the original type.
std::string IdOf(const cJSON* msg) {
  const cJSON* id = cJSON_GetObjectItem(msg, "id");
  if (cJSON_IsString(id)) { return id->valuestring; }
  if (cJSON_IsNumber(id)) { return std::to_string(static_cast<long long>(id->valuedouble)); }
  return "";
}

const char* ParseCommand(const cJSON* msg, panel::Command* cmd) {
  const cJSON* op = cJSON_GetObjectItem(msg, "op");
  const cJSON* value = cJSON_GetObjectItem(msg, "value");
  if (!cJSON_IsString(op)) { return "missing op"; }
  const char* o = op->valuestring;
  if (!strcmp(o, "set_mode")) {
    if (!cJSON_IsString(value)) { return "set_mode needs on, off or standby"; }
    cmd->op = panel::Op::kSetMode;
    if (!strcmp(value->valuestring, "on")) {
      cmd->state = tylo::kStateOn;
    } else if (!strcmp(value->valuestring, "off")) {
      cmd->state = tylo::kStateOff;
    } else if (!strcmp(value->valuestring, "standby")) {
      cmd->state = tylo::kStateStandby;
    } else {
      return "set_mode needs on, off or standby";
    }
  } else if (!strcmp(o, "set_temp")) {
    if (!cJSON_IsNumber(value) || value->valuedouble < 30 || value->valuedouble > 130) { return "bad temperature"; }
    cmd->op = panel::Op::kSetTemp;
    cmd->celsius = static_cast<float>(value->valuedouble);
  } else if (!strcmp(o, "set_bath_time")) {
    if (!cJSON_IsNumber(value) || value->valuedouble < 1 || value->valuedouble > 720) { return "bad bath time"; }
    cmd->op = panel::Op::kSetBathTime;
    cmd->value = static_cast<uint32_t>(value->valuedouble);
  } else if (!strcmp(o, "set_light")) {
    if (!cJSON_IsBool(value)) { return "set_light needs true or false"; }
    cmd->op = panel::Op::kSetLight;
    cmd->on = cJSON_IsTrue(value);
  } else if (!strcmp(o, "start_favorite")) {
    if (!cJSON_IsNumber(value) || value->valuedouble < 0 || value->valuedouble > 7) { return "bad favorite index"; }
    cmd->op = panel::Op::kStartFavorite;
    cmd->value = static_cast<uint32_t>(value->valuedouble);
  } else if (!strcmp(o, "save_favorite")) {
    if (!cJSON_IsObject(value)) { return "save_favorite needs an object"; }
    const cJSON* index = cJSON_GetObjectItem(value, "index");
    const cJSON* name = cJSON_GetObjectItem(value, "name");
    if (!cJSON_IsNumber(index) || index->valuedouble < 0 || index->valuedouble > 7 || !cJSON_IsString(name)) {
      return "bad favorite";
    }
    cmd->op = panel::Op::kSaveFavorite;
    cmd->favorite.index = static_cast<uint32_t>(index->valuedouble);
    cmd->favorite.name = name->valuestring;
    if (const cJSON* t = cJSON_GetObjectItem(value, "t_set"); cJSON_IsNumber(t)) {
      cmd->favorite.t_set = static_cast<float>(t->valuedouble);
    }
    if (const cJSON* b = cJSON_GetObjectItem(value, "bath_time_min"); cJSON_IsNumber(b)) {
      cmd->favorite.bath_time_min = static_cast<uint32_t>(b->valuedouble);
    }
    if (const cJSON* l = cJSON_GetObjectItem(value, "light"); cJSON_IsBool(l)) {
      cmd->favorite.light = cJSON_IsTrue(l);
    }
  } else if (!strcmp(o, "refresh")) {
    cmd->op = panel::Op::kRefresh;
  } else {
    return "unknown op";
  }
  return nullptr;
}

void OnMessage(const char* text, size_t len) {
  cJSON* msg = cJSON_ParseWithLength(text, len);
  if (!msg) {
    ESP_LOGW(kTag, "bad JSON from server");
    return;
  }
  const cJSON* type = cJSON_GetObjectItem(msg, "type");
  if (cJSON_IsString(type) && !strcmp(type->valuestring, "cmd")) {
    panel::Command cmd;
    cmd.id = IdOf(msg);
    if (const char* error = ParseCommand(msg, &cmd)) {
      SendAck(cmd.id, false, error);
    } else {
      panel::Submit(cmd);
    }
  } else if (cJSON_IsString(type) && !strcmp(type->valuestring, "watch")) {
    bool on = cJSON_IsTrue(cJSON_GetObjectItem(msg, "on"));
    if (on && !gWatched) { gNeedSnapshot = true; }  // Whoever just started watching needs the state now.
    gWatched = on;
    ESP_LOGI(kTag, "%s", on ? "watched: sending state" : "nobody watching: sending nothing");
  } else if (cJSON_IsString(type) && !strcmp(type->valuestring, "leds")) {
    status_led::SetEnabled(cJSON_IsTrue(cJSON_GetObjectItem(msg, "on")));
  } else if (cJSON_IsString(type) && !strcmp(type->valuestring, "ota")) {
    const cJSON* version = cJSON_GetObjectItem(msg, "version");
    const cJSON* url = cJSON_GetObjectItem(msg, "url");
    const cJSON* size = cJSON_GetObjectItem(msg, "size");
    // Only paths on our own server: never fetch firmware from a URL the message names.
    if (cJSON_IsString(version) && cJSON_IsString(url) && url->valuestring[0] == '/' && url->valuestring[1] != '/') {
      std::string full = std::string(TYLO_HTTP_BASE) + url->valuestring;
      ota::Start(full, version->valuestring, cJSON_IsNumber(size) ? static_cast<int>(size->valuedouble) : 0);
    } else {
      OnOtaStatus("failed", "", "bad ota message", -1);
    }
  }
  cJSON_Delete(msg);
}

void OnEvent(void*, esp_event_base_t, int32_t id, void* data) {
  auto* ev = static_cast<esp_websocket_event_data_t*>(data);
  switch (id) {
    case WEBSOCKET_EVENT_CONNECTED:
      ESP_LOGI(kTag, "connected to server");
      gConnected = true;
      gConnectedAt = esp_timer_get_time();
      gWatched = false;  // Until the server says otherwise.
      break;
    case WEBSOCKET_EVENT_DISCONNECTED:
    case WEBSOCKET_EVENT_CLOSED:
      if (gConnected) { ESP_LOGW(kTag, "disconnected from server"); }
      gConnected = false;
      gConnectedAt = 0;
      gWatched = false;
      break;
    case WEBSOCKET_EVENT_DATA:
      if (ev->op_code == 0x1 || (ev->op_code == 0x0 && !gRxBuf.empty())) {
        // Text frames may arrive in pieces: payload_offset/payload_len describe the whole message.
        if (ev->payload_offset == 0) { gRxBuf.clear(); }
        gRxBuf.append(ev->data_ptr, ev->data_len);
        if (ev->payload_offset + ev->data_len >= ev->payload_len) {
          OnMessage(gRxBuf.data(), gRxBuf.size());
          gRxBuf.clear();
        }
      }
      break;
    case WEBSOCKET_EVENT_ERROR: ESP_LOGW(kTag, "websocket error"); break;
    default: break;
  }
}

void Task(void*) {
  uint32_t last_changes = panel::ChangeCounter();
  int64_t last_sent = 0;
  bool said_hello = false;
  // Start the WebSocket once Wi-Fi is up; after that it reconnects on its own.
  while (!wifi::IsConnected()) { vTaskDelay(pdMS_TO_TICKS(200)); }
  esp_websocket_client_start(gClient);
  int64_t last_connected = esp_timer_get_time();
  while (true) {
    vTaskDelay(pdMS_TO_TICKS(100));
    int64_t now = esp_timer_get_time();
    if (!gConnected) {
      said_hello = false;
      if (!wifi::IsConnected()) {
        last_connected = now;  // A Wi-Fi outage is Wi-Fi's business; it reconnects on its own.
      } else if (now - last_connected > kRebootWithoutServerUs) {
        ESP_LOGE(kTag, "no server connection for 30 minutes; rebooting");
        esp_restart();
      }
      continue;
    }
    last_connected = now;
    if (!said_hello) {
      cJSON* hello = NewMessage("hello");
      cJSON_AddStringToObject(hello, "fw", esp_app_get_description()->version);
      SendJson(hello);
      said_hello = true;
    }
    uint32_t changes = panel::ChangeCounter();
    bool changed = changes != last_changes;
    if (!gWatched) { continue; }  // Nobody is looking: share nothing.
    // Coalesce bursts (the full state after login is dozens of datagrams) into one message.
    if (gNeedSnapshot || (changed && now - last_sent > kCoalesceUs) || now - last_sent > kHeartbeatUs) {
      gNeedSnapshot = false;
      last_changes = changes;
      last_sent = now;
      SendSnapshot();
    }
  }
}

}  // namespace

void Start() {
  ota::SetStatusCallback(&OnOtaStatus);
  panel::Start(&SendAck);
  static std::string headers = "Authorization: Bearer " TYLO_DEVICE_TOKEN "\r\n";
  esp_websocket_client_config_t cfg = {};
  cfg.uri = TYLO_WS_URL;
  cfg.headers = headers.c_str();
  cfg.crt_bundle_attach = esp_crt_bundle_attach;
  cfg.reconnect_timeout_ms = 5000;
  cfg.network_timeout_ms = 15000;
  cfg.ping_interval_sec = 20;
  cfg.pingpong_timeout_sec = 60;
  // Without this the client stops for good when the server closes cleanly, e.g. on a redeploy.
  cfg.enable_close_reconnect = true;
  cfg.buffer_size = 2048;
  cfg.task_stack = 6144;
  gClient = esp_websocket_client_init(&cfg);
  esp_websocket_register_events(gClient, WEBSOCKET_EVENT_ANY, &OnEvent, nullptr);
  xTaskCreate(&Task, "uplink", 6144, nullptr, 5, nullptr);
}

bool IsConnected() { return gConnected; }

int UptimeS() {
  int64_t at = gConnectedAt;
  return at ? static_cast<int>((esp_timer_get_time() - at) / 1'000'000) : 0;
}

}  // namespace uplink

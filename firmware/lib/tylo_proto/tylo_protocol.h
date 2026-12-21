// Tylö panel protocol: message builders, parsers and the sauna state model.
// Pure C++17 with no ESP-IDF dependency so it can be unit-tested on the host.
// Mirrors python/tylo/messages.py and python/tylo/state.py; see proto/tylo.proto.
#pragma once

#include <array>
#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <vector>

namespace tylo {

constexpr uint16_t kDiscoveryPort = 54377;
constexpr uint16_t kAnnounceRequestPort = 54378;

constexpr uint32_t kProfileSmartPhoneApp = 20;
constexpr uint32_t kProfileHomeAutomation = 30;

enum ConnectStatus : uint32_t {
  kConnectAccepted = 10,
  kConnectWrongPin = 20,
  kConnectIncompatible = 21,
  kConnectRejected = 22,
  kConnectNoDoorSwitch = 23,
};
const char* ConnectStatusName(uint32_t status);

enum PanelState : uint32_t {
  kStateOff = 10,
  kStateOn = 11,
  kStateStandby = 12,
  kStateDryUp = 13,
  kStateCleanup = 14,
  kStateDescaling = 15,
};
const char* PanelStateName(uint32_t state);

inline uint32_t CelsiusToWire(float c) { return static_cast<uint32_t>(c * 9.0f + 0.5f); }
inline float WireToCelsius(uint32_t v) { return static_cast<float>(static_cast<int>(v * 10 / 9.0f + 0.5f)) / 10.0f; }

using Bytes = std::vector<uint8_t>;

struct Favorite {
  uint32_t index = 0;
  bool valid = true;
  std::string name;
  std::optional<float> t_set;
  std::optional<uint32_t> bath_time_min;
  std::optional<bool> light;
};

struct CalendarProgram {
  uint32_t index = 0;
  bool valid = true;
  std::optional<uint64_t> time;  // ms since 2000-01-01, panel local time.
  std::optional<uint32_t> bath_time_min;
  std::optional<float> t_set;
  bool weekly = false;
  bool ready_at = false;
  bool standby = false;
  std::optional<uint32_t> favorite;
};

struct ErrorPost {
  uint32_t index = 0;
  bool valid = false;
  std::optional<uint64_t> raise_time;
  std::optional<uint32_t> code;
  bool acknowledged = false;
};

struct Announcement {
  std::string system_id;
  uint32_t port = 0;
  std::optional<uint32_t> brand;
  std::optional<uint32_t> board_type;
  std::string name;
};
// Returns nullopt if `data` is not an announcement.
std::optional<Announcement> ParseAnnouncement(const uint8_t* data, size_t len);

struct ConnectReply {
  uint32_t status = 0;
  std::string system_id;
  std::optional<uint32_t> keepalive_timeout_s;
  std::optional<uint32_t> lost_timeout_s;
  std::optional<uint32_t> board_type;
  std::string name;
};

// Everything one panel datagram can carry.
struct PanelUpdate {
  std::optional<ConnectReply> connect_reply;
  bool no_connection = false;
  std::optional<uint32_t> keep_alive_seq;
  std::map<uint32_t, uint32_t> integers;
  std::map<uint32_t, bool> booleans;
  std::optional<uint32_t> temperature_unit;
  std::optional<bool> temperature_filtered;     // User setting: show the smoothed temperature.
  std::optional<uint32_t> current_temperature;  // presented_value (smoothed), wire units.
  std::optional<uint32_t> state;
  std::vector<Favorite> favorites;
  std::vector<CalendarProgram> calendar;
  std::vector<ErrorPost> errors;
};
// Returns false if the datagram is malformed.
bool ParsePanelMessage(const uint8_t* data, size_t len, PanelUpdate* out);

// The sauna as seen by a client.
struct SaunaState {
  std::string system_id;
  std::string name;
  std::optional<uint32_t> mode;
  bool fahrenheit = false;
  // t_cur is what the official app would show: the smoothed value when the panel's "filtered"
  // setting is on, else the raw room temperature, falling back to whichever we have.
  std::optional<float> t_cur, t_set, t_min, t_max;
  std::optional<float> t_room, t_smoothed;
  bool temperature_filtered = false;
  std::optional<bool> light;
  std::optional<uint32_t> bath_time_min, max_bath_time_min, run_time_left_min, time_to_allowed_start_min;
  std::optional<bool> door_switch;
  std::array<std::optional<Favorite>, 8> favorites;
  std::map<uint32_t, CalendarProgram> calendar;
  std::map<uint32_t, ErrorPost> errors;

  // Applies an update; returns true if anything changed.
  bool Apply(const PanelUpdate& u);
};

// Client -> panel messages.
Bytes BuildAnnouncementRequest(uint32_t profile = kProfileSmartPhoneApp);
// An empty `pin` sends the factory default "0000", like the official app: the field is mandatory.
Bytes BuildConnectRequest(const std::string& pin, uint32_t profile, const std::string& app_version);
Bytes BuildDisconnectRequest();
Bytes BuildKeepAlive(uint32_t seq);
Bytes BuildSendStateRequest();
Bytes BuildSetState(uint32_t state);
Bytes BuildSetTargetTemperature(float celsius);
Bytes BuildSetBathTime(uint32_t minutes);
Bytes BuildStartFavorite(uint32_t index);
Bytes BuildSetLight(bool on);
Bytes BuildSaveFavorite(const Favorite& fav);

}  // namespace tylo

#include "tylo_protocol.h"

#include "pb.h"

namespace tylo {
namespace {

// ExternalToSauna fields.
constexpr uint32_t kE2SConnectRequest = 1000;
constexpr uint32_t kE2SDisconnectRequest = 1001;
constexpr uint32_t kE2SKeepAlive = 1002;
constexpr uint32_t kE2SGeneralCommand = 1040;
constexpr uint32_t kE2SIntegerValue = 1050;
constexpr uint32_t kE2SBooleanValue = 1060;
constexpr uint32_t kE2SFavorite = 1070;
constexpr uint32_t kE2SSaunaState = 1080;

// SaunaToExternal fields.
constexpr uint32_t kS2EConnectReply = 2000;
constexpr uint32_t kS2ENoConnection = 2001;
constexpr uint32_t kS2EKeepAlive = 2002;
constexpr uint32_t kS2EIntegerValue = 2010;
constexpr uint32_t kS2EBooleanValue = 2011;
constexpr uint32_t kS2EUserSettings = 2020;
constexpr uint32_t kS2EPresentedValue = 2030;
constexpr uint32_t kS2EFavorite = 2040;
constexpr uint32_t kS2ECalendar = 2045;
constexpr uint32_t kS2ESaunaState = 2050;
constexpr uint32_t kS2EError = 2080;

constexpr uint32_t kCmdSendState = 3;
constexpr uint32_t kReqTargetTemperature = 10;
constexpr uint32_t kReqBathTime = 14;
constexpr uint32_t kReqStartFavorite = 16;

constexpr uint32_t kValTargetTemperature = 10;
constexpr uint32_t kValExternalTemperature = 12;
constexpr uint32_t kValLowerLimit = 13;
constexpr uint32_t kValUpperLimit = 14;
constexpr uint32_t kValBathTime = 17;
constexpr uint32_t kValMaxBathTime = 18;
constexpr uint32_t kValRunTimeLeft = 22;
constexpr uint32_t kValTimeToAllowedStart = 23;

constexpr uint32_t kBoolLight = 10;
constexpr uint32_t kBoolDoorSwitch = 15;
constexpr uint32_t kUnitFahrenheit = 11;
constexpr uint32_t kTempPresentationFiltered = 10;

// Collects a repeated uint32 field (packed or unpacked) while iterating.
void CollectUints(const pb::Field& f, std::vector<uint32_t>* out) {
  if (f.type == pb::kVarint) {
    out->push_back(static_cast<uint32_t>(f.value));
  } else if (f.type == pb::kLen) {
    pb::AppendPackedVarints(f.data, f.len, out);
  }
}

std::string AsString(const pb::Field& f) {
  return f.type == pb::kLen ? std::string(reinterpret_cast<const char*>(f.data), f.len) : std::string();
}

Favorite ParseFavorite(const uint8_t* data, size_t len) {
  Favorite fav;
  fav.valid = false;
  std::vector<uint32_t> name;
  pb::Reader r(data, len);
  pb::Field f;
  while (r.Next(&f)) {
    switch (f.number) {
      case 1: fav.index = static_cast<uint32_t>(f.value); break;
      case 2: fav.valid = f.value != 0; break;
      case 3: CollectUints(f, &name); break;
      case 5: fav.t_set = WireToCelsius(static_cast<uint32_t>(f.value)); break;
      case 6: fav.bath_time_min = static_cast<uint32_t>(f.value); break;
      case 7: fav.light = f.value != 0; break;
      default: break;
    }
  }
  fav.name = pb::Utf16ToUtf8(name);
  return fav;
}

pb::Writer FavoriteWriter(const Favorite& fav) {
  pb::Writer w;
  w.Uint(1, fav.index).Bool(2, fav.valid);
  if (fav.valid) {
    w.Utf16(3, fav.name);
    if (fav.t_set) { w.Uint(5, CelsiusToWire(*fav.t_set)); }
    if (fav.bath_time_min) { w.Uint(6, *fav.bath_time_min); }
    if (fav.light) { w.Bool(7, *fav.light); }
  }
  return w;
}

Bytes Wrap(uint32_t field, const pb::Writer& inner) {
  pb::Writer w;
  w.Message(field, inner);
  return w.bytes();
}

}  // namespace

const char* ConnectStatusName(uint32_t status) {
  switch (status) {
    case kConnectAccepted: return "accepted";
    case kConnectWrongPin: return "wrong_pin";
    case kConnectIncompatible: return "incompatible";
    case kConnectRejected: return "rejected";
    case kConnectNoDoorSwitch: return "no_door_switch";
    default: return "unknown";
  }
}

const char* PanelStateName(uint32_t state) {
  switch (state) {
    case kStateOff: return "off";
    case kStateOn: return "on";
    case kStateStandby: return "standby";
    case kStateDryUp: return "dryup";
    case kStateCleanup: return "cleanup";
    case kStateDescaling: return "descaling";
    default: return "unknown";
  }
}

std::optional<Announcement> ParseAnnouncement(const uint8_t* data, size_t len) {
  Announcement a;
  std::vector<uint32_t> name;
  pb::Reader r(data, len);
  pb::Field f;
  while (r.Next(&f)) {
    switch (f.number) {
      case 1: a.system_id = AsString(f); break;
      case 2: a.port = static_cast<uint32_t>(f.value); break;
      case 3: a.brand = static_cast<uint32_t>(f.value); break;
      case 4: a.board_type = static_cast<uint32_t>(f.value); break;
      case 5: CollectUints(f, &name); break;
      default: break;
    }
  }
  if (!r.ok() || a.system_id.empty() || a.port == 0 || a.port > 65535) { return std::nullopt; }
  a.name = pb::Utf16ToUtf8(name);
  return a;
}

bool ParsePanelMessage(const uint8_t* data, size_t len, PanelUpdate* out) {
  pb::Reader r(data, len);
  pb::Field f;
  while (r.Next(&f)) {
    if (f.type != pb::kLen) { continue; }
    pb::Reader inner(f.data, f.len);
    pb::Field g;
    switch (f.number) {
      case kS2EConnectReply: {
        ConnectReply cr;
        std::vector<uint32_t> name;
        while (inner.Next(&g)) {
          switch (g.number) {
            case 1: cr.status = static_cast<uint32_t>(g.value); break;
            case 2: cr.system_id = AsString(g); break;
            case 4: cr.keepalive_timeout_s = static_cast<uint32_t>(g.value); break;
            case 5: cr.lost_timeout_s = static_cast<uint32_t>(g.value); break;
            case 6: cr.board_type = static_cast<uint32_t>(g.value); break;
            case 7: CollectUints(g, &name); break;
            default: break;
          }
        }
        cr.name = pb::Utf16ToUtf8(name);
        out->connect_reply = cr;
        break;
      }
      case kS2ENoConnection: out->no_connection = true; break;
      case kS2EKeepAlive:
        out->keep_alive_seq = 0;
        while (inner.Next(&g)) {
          if (g.number == 1) { out->keep_alive_seq = static_cast<uint32_t>(g.value); }
        }
        break;
      case kS2EIntegerValue:
      case kS2EBooleanValue: {
        std::optional<uint32_t> key, value;
        while (inner.Next(&g)) {
          if (g.number == 1) { key = static_cast<uint32_t>(g.value); }
          if (g.number == 2) { value = static_cast<uint32_t>(g.value); }
        }
        if (key && value) {
          if (f.number == kS2EIntegerValue) {
            out->integers[*key] = *value;
          } else {
            out->booleans[*key] = *value != 0;
          }
        }
        break;
      }
      case kS2EUserSettings:
        while (inner.Next(&g)) {
          if (g.number == 1) { out->temperature_unit = static_cast<uint32_t>(g.value); }
          if (g.number == 2) { out->temperature_filtered = g.value == kTempPresentationFiltered; }
        }
        break;
      case kS2EPresentedValue:
        while (inner.Next(&g)) {
          if (g.number == 1) { out->current_temperature = static_cast<uint32_t>(g.value); }
        }
        break;
      case kS2EFavorite: out->favorites.push_back(ParseFavorite(f.data, f.len)); break;
      case kS2ECalendar: {
        CalendarProgram p;
        p.valid = false;
        while (inner.Next(&g)) {
          switch (g.number) {
            case 1: p.index = static_cast<uint32_t>(g.value); break;
            case 2: p.valid = g.value != 0; break;
            case 3: p.time = g.value; break;
            case 4: p.bath_time_min = static_cast<uint32_t>(g.value); break;
            case 6: p.t_set = WireToCelsius(static_cast<uint32_t>(g.value)); break;
            case 7: p.weekly = g.value != 0; break;
            case 8: p.ready_at = g.value == 2; break;
            case 9: p.standby = g.value != 0; break;
            case 10:
              if (g.value != 100) { p.favorite = static_cast<uint32_t>(g.value); }
              break;
            default: break;
          }
        }
        out->calendar.push_back(p);
        break;
      }
      case kS2ESaunaState:
        while (inner.Next(&g)) {
          if (g.number == 11) { out->state = static_cast<uint32_t>(g.value); }
        }
        break;
      case kS2EError: {
        ErrorPost e;
        while (inner.Next(&g)) {
          switch (g.number) {
            case 1: e.index = static_cast<uint32_t>(g.value); break;
            case 2: e.valid = g.value != 0; break;
            case 3: e.raise_time = g.value; break;
            case 4: e.code = static_cast<uint32_t>(g.value); break;
            case 5: e.acknowledged = g.value != 0; break;
            default: break;
          }
        }
        out->errors.push_back(e);
        break;
      }
      default: break;
    }
  }
  return r.ok();
}

bool SaunaState::Apply(const PanelUpdate& u) {
  bool changed = false;
  auto set = [&changed](auto& field, const auto& value) {
    if (field != value) {
      field = value;
      changed = true;
    }
  };
  if (u.connect_reply) {
    if (!u.connect_reply->system_id.empty()) { set(system_id, u.connect_reply->system_id); }
    if (!u.connect_reply->name.empty()) { set(name, u.connect_reply->name); }
  }
  auto integer = [&u](uint32_t key) -> std::optional<uint32_t> {
    auto it = u.integers.find(key);
    return it == u.integers.end() ? std::nullopt : std::optional<uint32_t>(it->second);
  };
  if (auto v = integer(kValTargetTemperature)) { set(t_set, std::optional<float>(WireToCelsius(*v))); }
  if (auto v = integer(kValLowerLimit)) { set(t_min, std::optional<float>(WireToCelsius(*v))); }
  if (auto v = integer(kValUpperLimit)) { set(t_max, std::optional<float>(WireToCelsius(*v))); }
  if (auto v = integer(kValBathTime)) { set(bath_time_min, v); }
  if (auto v = integer(kValMaxBathTime)) { set(max_bath_time_min, v); }
  if (auto v = integer(kValRunTimeLeft)) { set(run_time_left_min, v); }
  if (auto v = integer(kValTimeToAllowedStart)) { set(time_to_allowed_start_min, v); }
  if (auto it = u.booleans.find(kBoolLight); it != u.booleans.end()) { set(light, std::optional<bool>(it->second)); }
  if (auto it = u.booleans.find(kBoolDoorSwitch); it != u.booleans.end()) {
    set(door_switch, std::optional<bool>(it->second));
  }
  if (u.temperature_unit) { set(fahrenheit, *u.temperature_unit == kUnitFahrenheit); }
  if (auto v = integer(kValExternalTemperature)) { set(t_room, std::optional<float>(WireToCelsius(*v))); }
  if (u.current_temperature) { set(t_smoothed, std::optional<float>(WireToCelsius(*u.current_temperature))); }
  if (u.temperature_filtered) { set(temperature_filtered, *u.temperature_filtered); }
  set(t_cur, (temperature_filtered && t_smoothed) || !t_room ? t_smoothed : t_room);
  if (u.state) { set(mode, u.state); }
  for (const Favorite& fav : u.favorites) {
    if (fav.index >= favorites.size()) { continue; }
    changed = true;
    if (fav.valid) {
      favorites[fav.index] = fav;
    } else {
      favorites[fav.index].reset();
    }
  }
  for (const CalendarProgram& p : u.calendar) {
    changed = true;
    if (p.valid) {
      calendar[p.index] = p;
    } else {
      calendar.erase(p.index);
    }
  }
  for (const ErrorPost& e : u.errors) {
    changed = true;
    if (e.valid) {
      errors[e.index] = e;
    } else {
      errors.erase(e.index);
    }
  }
  return changed;
}

Bytes BuildAnnouncementRequest(uint32_t profile) {
  pb::Writer w;
  w.Uint(1, profile);
  return w.bytes();
}

Bytes BuildConnectRequest(const std::string& pin, uint32_t profile, const std::string& app_version) {
  pb::Writer inner;
  inner.Uint(1, profile);
  inner.String(2, pin.empty() ? "0000" : pin);
  inner.Utf16(5, "tylo-remote");
  if (!app_version.empty()) { inner.Utf16(6, app_version); }
  pb::Writer features;
  features.Bool(10, true);
  inner.Message(7, features);
  return Wrap(kE2SConnectRequest, inner);
}

Bytes BuildDisconnectRequest() { return Wrap(kE2SDisconnectRequest, pb::Writer()); }

Bytes BuildKeepAlive(uint32_t seq) {
  pb::Writer inner;
  inner.Uint(1, seq);
  return Wrap(kE2SKeepAlive, inner);
}

Bytes BuildSendStateRequest() {
  pb::Writer inner;
  inner.Uint(1, kCmdSendState);
  return Wrap(kE2SGeneralCommand, inner);
}

Bytes BuildSetState(uint32_t state) {
  pb::Writer inner;
  inner.Uint(10, state);
  return Wrap(kE2SSaunaState, inner);
}

static Bytes IntegerRequest(uint32_t key, uint32_t value) {
  pb::Writer inner;
  inner.Uint(1, key).Uint(2, value);
  return Wrap(kE2SIntegerValue, inner);
}

Bytes BuildSetTargetTemperature(float celsius) { return IntegerRequest(kReqTargetTemperature, CelsiusToWire(celsius)); }
Bytes BuildSetBathTime(uint32_t minutes) { return IntegerRequest(kReqBathTime, minutes); }
Bytes BuildStartFavorite(uint32_t index) { return IntegerRequest(kReqStartFavorite, index); }

Bytes BuildSetLight(bool on) {
  pb::Writer inner;
  inner.Uint(1, kBoolLight).Uint(2, on ? 1 : 0);
  return Wrap(kE2SBooleanValue, inner);
}

Bytes BuildSaveFavorite(const Favorite& fav) { return Wrap(kE2SFavorite, FavoriteWriter(fav)); }

}  // namespace tylo

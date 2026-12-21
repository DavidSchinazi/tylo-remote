// Host tests for the protocol library, against the vectors shared with python/tests.
#include <unity.h>

#include <string>

#include "pb.h"
#include "tylo_protocol.h"
#include "vectors.h"

using tylo::Bytes;

static std::string Hex(const Bytes& b) {
  static const char* digits = "0123456789abcdef";
  std::string s;
  for (uint8_t c : b) {
    s.push_back(digits[c >> 4]);
    s.push_back(digits[c & 15]);
  }
  return s;
}

static Bytes Unhex(const char* hex) {
  Bytes out;
  for (size_t i = 0; hex[i] && hex[i + 1]; i += 2) {
    auto nib = [](char c) { return c <= '9' ? c - '0' : c - 'a' + 10; };
    out.push_back(static_cast<uint8_t>(nib(hex[i]) << 4 | nib(hex[i + 1])));
  }
  return out;
}

#define ASSERT_HEX(expected, bytes) TEST_ASSERT_EQUAL_STRING(expected, Hex(bytes).c_str())

void setUp() {}
void tearDown() {}

void test_client_messages_match_vectors() {
  ASSERT_HEX(kVec_connect_no_pin, tylo::BuildConnectRequest("", tylo::kProfileSmartPhoneApp, "1.0"));
  ASSERT_HEX(kVec_connect_pin, tylo::BuildConnectRequest("1234", tylo::kProfileSmartPhoneApp, "1.0"));
  ASSERT_HEX(kVec_keep_alive_7, tylo::BuildKeepAlive(7));
  ASSERT_HEX(kVec_send_state, tylo::BuildSendStateRequest());
  ASSERT_HEX(kVec_state_on, tylo::BuildSetState(tylo::kStateOn));
  ASSERT_HEX(kVec_state_off, tylo::BuildSetState(tylo::kStateOff));
  ASSERT_HEX(kVec_target_80, tylo::BuildSetTargetTemperature(80));
  ASSERT_HEX(kVec_bath_time_90, tylo::BuildSetBathTime(90));
  ASSERT_HEX(kVec_light_on, tylo::BuildSetLight(true));
  ASSERT_HEX(kVec_start_favorite_2, tylo::BuildStartFavorite(2));
  ASSERT_HEX(kVec_announcement_request, tylo::BuildAnnouncementRequest());
  tylo::Favorite fav;
  fav.index = 3;
  fav.name = "Eve";
  fav.t_set = 85;
  fav.bath_time_min = 120;
  fav.light = true;
  ASSERT_HEX(kVec_save_favorite, tylo::BuildSaveFavorite(fav));
}

void test_parse_announcement() {
  Bytes b = Unhex(kPanel_announcement);
  auto a = tylo::ParseAnnouncement(b.data(), b.size());
  TEST_ASSERT_TRUE(a.has_value());
  TEST_ASSERT_EQUAL_STRING("0b9f3f0e-1111-2222-3333-444455556666", a->system_id.c_str());
  TEST_ASSERT_EQUAL_UINT32(42156, a->port);
  TEST_ASSERT_EQUAL_STRING("Sauna", a->name.c_str());
  // A session message is not an announcement.
  Bytes s = Unhex(kPanel_state_update);
  TEST_ASSERT_FALSE(tylo::ParseAnnouncement(s.data(), s.size()).has_value());
}

void test_parse_connect_reply() {
  Bytes b = Unhex(kPanel_connect_reply_accepted);
  tylo::PanelUpdate u;
  TEST_ASSERT_TRUE(tylo::ParsePanelMessage(b.data(), b.size(), &u));
  TEST_ASSERT_TRUE(u.connect_reply.has_value());
  TEST_ASSERT_EQUAL_UINT32(tylo::kConnectAccepted, u.connect_reply->status);
  TEST_ASSERT_EQUAL_UINT32(10, *u.connect_reply->keepalive_timeout_s);
  TEST_ASSERT_EQUAL_UINT32(30, *u.connect_reply->lost_timeout_s);
}

void test_state_update() {
  Bytes b = Unhex(kPanel_state_update);
  tylo::PanelUpdate u;
  TEST_ASSERT_TRUE(tylo::ParsePanelMessage(b.data(), b.size(), &u));
  tylo::SaunaState s;
  TEST_ASSERT_TRUE(s.Apply(u));
  TEST_ASSERT_EQUAL_UINT32(tylo::kStateOn, *s.mode);
  TEST_ASSERT_EQUAL_FLOAT(80.0f, *s.t_set);
  TEST_ASSERT_EQUAL_FLOAT(62.2f, *s.t_cur);
  TEST_ASSERT_EQUAL_UINT32(90, *s.bath_time_min);
  TEST_ASSERT_EQUAL_UINT32(75, *s.run_time_left_min);
  TEST_ASSERT_TRUE(*s.light);
  TEST_ASSERT_FALSE(s.fahrenheit);
  TEST_ASSERT_TRUE(s.favorites[0].has_value());
  TEST_ASSERT_EQUAL_STRING("Evening", s.favorites[0]->name.c_str());
}

static float TCurOf(const char* hex) {
  Bytes b = Unhex(hex);
  tylo::PanelUpdate u;
  TEST_ASSERT_TRUE(tylo::ParsePanelMessage(b.data(), b.size(), &u));
  tylo::SaunaState s;
  s.Apply(u);
  TEST_ASSERT_TRUE(s.t_cur.has_value());
  return *s.t_cur;
}

void test_temperature_follows_filter_setting() {
  TEST_ASSERT_EQUAL_FLOAT(55.0f, TCurOf(kPanel_room_temperature));
  TEST_ASSERT_EQUAL_FLOAT(50.0f, TCurOf(kPanel_filtered_temperature));
}

void test_malformed_input() {
  const uint8_t truncated[] = {0x0a, 0x05, 'a', 'b'};
  tylo::PanelUpdate u;
  TEST_ASSERT_FALSE(tylo::ParsePanelMessage(truncated, sizeof(truncated), &u));
  TEST_ASSERT_FALSE(tylo::ParseAnnouncement(truncated, sizeof(truncated)).has_value());
}

void test_utf16_roundtrip() {
  std::string text = "Bastu \xc3\xb6 \xf0\x9f\x94\xa5";  // "Bastu ö 🔥"
  auto units16 = tylo::pb::Utf8ToUtf16(text);
  std::vector<uint32_t> units(units16.begin(), units16.end());
  TEST_ASSERT_EQUAL_STRING(text.c_str(), tylo::pb::Utf16ToUtf8(units).c_str());
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_client_messages_match_vectors);
  RUN_TEST(test_parse_announcement);
  RUN_TEST(test_parse_connect_reply);
  RUN_TEST(test_state_update);
  RUN_TEST(test_temperature_follows_filter_setting);
  RUN_TEST(test_malformed_input);
  RUN_TEST(test_utf16_roundtrip);
  return UNITY_END();
}

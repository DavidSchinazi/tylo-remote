#include "panel_client.h"

#include <arpa/inet.h>
#include <sys/socket.h>

#include <algorithm>
#include <atomic>
#include <cstring>
#include <mutex>

#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "generated/config.h"
#include "wifi.h"

namespace panel {
namespace {

constexpr char kTag[] = "panel";
constexpr int64_t kDiscoverRetryUs = 3'000'000;
constexpr int64_t kRejectedRetryUs = 30'000'000;
constexpr int64_t kLoginTimeoutUs = 3'000'000;

std::mutex gMutex;
tylo::SaunaState gState;
Status gStatus;
std::atomic<uint32_t> gChanges{0};
QueueHandle_t gQueue = nullptr;
ResultCallback gOnResult = nullptr;

// Task-local session state.
int gCtrlSock = -1;
int gDiscSock = -1;
std::string gSystemId;
uint32_t gKeepaliveS = 10;
uint32_t gLostS = 30;
uint32_t gSeq = 0;
int64_t gLastRx = 0;
int64_t gNextAction = 0;
int64_t gLoginSentAt = 0;
int64_t gBackoffUs = 1'000'000;

void SetPhase(Phase p) {
  std::lock_guard<std::mutex> lock(gMutex);
  if (gStatus.phase != p) {
    ESP_LOGI(kTag, "phase %s -> %s", PhaseName(gStatus.phase), PhaseName(p));
    gStatus.phase = p;
    gChanges++;
  }
}

Phase GetPhase() {
  std::lock_guard<std::mutex> lock(gMutex);
  return gStatus.phase;
}

int OpenSocket(uint16_t port, bool reuse) {
  int s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (s < 0) { return -1; }
  int one = 1;
  setsockopt(s, SOL_SOCKET, SO_BROADCAST, &one, sizeof(one));
  if (reuse) { setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one)); }
  sockaddr_in addr = {};
  addr.sin_family = AF_INET;
  addr.sin_port = htons(port);
  addr.sin_addr.s_addr = htonl(INADDR_ANY);
  if (bind(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
    ESP_LOGE(kTag, "bind %u failed: errno %d", port, errno);
    close(s);
    return -1;
  }
  return s;
}

void SendTo(const tylo::Bytes& data, const char* ip, uint16_t port) {
  sockaddr_in addr = {};
  addr.sin_family = AF_INET;
  addr.sin_port = htons(port);
  inet_aton(ip, &addr.sin_addr);
  sendto(gCtrlSock, data.data(), data.size(), 0, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
}

void SendToPanel(const tylo::Bytes& data) {
  std::string ip;
  uint16_t port;
  {
    std::lock_guard<std::mutex> lock(gMutex);
    ip = gStatus.ip;
    port = gStatus.port;
  }
  if (!ip.empty() && port) { SendTo(data, ip.c_str(), port); }
}

void EnterConnecting();

void OnAnnouncement(const tylo::Announcement& a, const char* ip) {
  if (TYLO_PANEL_HOST[0] && strcmp(ip, TYLO_PANEL_HOST) != 0) { return; }
  Phase phase = GetPhase();
  bool moved;
  {
    std::lock_guard<std::mutex> lock(gMutex);
    moved = a.system_id == gSystemId && (gStatus.port != a.port || gStatus.ip != ip);
  }
  if (phase == Phase::kDiscovering || moved) {
    if (moved) { ESP_LOGI(kTag, "panel moved to %s:%lu; reconnecting", ip, static_cast<unsigned long>(a.port)); }
    {
      std::lock_guard<std::mutex> lock(gMutex);
      gStatus.ip = ip;
      gStatus.port = static_cast<uint16_t>(a.port);
      gChanges++;
    }
    gSystemId = a.system_id;
    EnterConnecting();
  }
}

void OnPanelMessage(const uint8_t* data, size_t len) {
  tylo::PanelUpdate u;
  if (!tylo::ParsePanelMessage(data, len, &u)) {
    ESP_LOGD(kTag, "malformed datagram (%u bytes)", static_cast<unsigned>(len));
    return;
  }
  gLastRx = esp_timer_get_time();
  if (u.connect_reply && GetPhase() == Phase::kConnecting) {
    const tylo::ConnectReply& cr = *u.connect_reply;
    if (cr.status == tylo::kConnectAccepted) {
      gKeepaliveS = cr.keepalive_timeout_s.value_or(10);
      gLostS = cr.lost_timeout_s.value_or(30);
      gBackoffUs = 1'000'000;
      {
        std::lock_guard<std::mutex> lock(gMutex);
        gStatus.last_reject.clear();
      }
      SetPhase(Phase::kConnected);
      SendToPanel(tylo::BuildSendStateRequest());
      gNextAction = esp_timer_get_time() + std::max<int64_t>(1, gKeepaliveS / 2) * 1'000'000;
    } else {
      ESP_LOGW(kTag, "login rejected: %s", tylo::ConnectStatusName(cr.status));
      {
        std::lock_guard<std::mutex> lock(gMutex);
        gStatus.last_reject = tylo::ConnectStatusName(cr.status);
      }
      SetPhase(Phase::kRejected);
      gNextAction = esp_timer_get_time() + kRejectedRetryUs;
    }
  }
  if (u.no_connection && GetPhase() == Phase::kConnected) {
    ESP_LOGI(kTag, "panel reports no connection; logging in again");
    EnterConnecting();
  }
  std::lock_guard<std::mutex> lock(gMutex);
  if (gState.Apply(u)) { gChanges++; }
}

void Receive(int sock, bool discovery) {
  static uint8_t buf[4096];
  sockaddr_in from = {};
  socklen_t fromlen = sizeof(from);
  int n = recvfrom(sock, buf, sizeof(buf), MSG_DONTWAIT, reinterpret_cast<sockaddr*>(&from), &fromlen);
  if (n <= 0) { return; }
  char ip[16];
  inet_ntoa_r(from.sin_addr, ip, sizeof(ip));
  // Announcements use field numbers 1..7, session messages 2000+, so the parsers can't confuse them.
  if (auto a = tylo::ParseAnnouncement(buf, n)) {
    OnAnnouncement(*a, ip);
    return;
  }
  if (discovery) { return; }
  {
    std::lock_guard<std::mutex> lock(gMutex);
    if (gStatus.ip != ip) { return; }
  }
  OnPanelMessage(buf, n);
}

void Execute(const Command& cmd) {
  if (GetPhase() != Phase::kConnected) {
    gOnResult(cmd.id, false, "sauna panel is not connected");
    return;
  }
  switch (cmd.op) {
    case Op::kSetMode: SendToPanel(tylo::BuildSetState(cmd.state)); break;
    case Op::kSetTemp: SendToPanel(tylo::BuildSetTargetTemperature(cmd.celsius)); break;
    case Op::kSetBathTime: SendToPanel(tylo::BuildSetBathTime(cmd.value)); break;
    case Op::kSetLight: SendToPanel(tylo::BuildSetLight(cmd.on)); break;
    case Op::kStartFavorite: SendToPanel(tylo::BuildStartFavorite(cmd.value)); break;
    case Op::kSaveFavorite: SendToPanel(tylo::BuildSaveFavorite(cmd.favorite)); break;
    case Op::kRefresh: SendToPanel(tylo::BuildSendStateRequest()); break;
  }
  gOnResult(cmd.id, true, nullptr);
}

void EnterConnecting() {
  gLoginSentAt = 0;
  SetPhase(Phase::kConnecting);
}

void Tick() {
  if (!wifi::IsConnected()) { return; }  // Nothing we send would get anywhere yet.
  int64_t now = esp_timer_get_time();
  switch (GetPhase()) {
    case Phase::kDiscovering:
      if (now >= gNextAction) {
        const char* target = TYLO_PANEL_HOST[0] ? TYLO_PANEL_HOST : "255.255.255.255";
        SendTo(tylo::BuildAnnouncementRequest(TYLO_PANEL_PROFILE), target, tylo::kAnnounceRequestPort);
        gNextAction = now + kDiscoverRetryUs;
      }
      break;
    case Phase::kRejected:
      // Try again now and then: the door switch may get fixed, or the PIN set back.
      if (now >= gNextAction) { EnterConnecting(); }
      break;
    case Phase::kConnecting:
      if (gLoginSentAt == 0) {
        SendToPanel(tylo::BuildConnectRequest(TYLO_PANEL_PIN, TYLO_PANEL_PROFILE, esp_app_get_description()->version));
        gLoginSentAt = now;
      } else if (now - gLoginSentAt >= kLoginTimeoutUs) {
        // No reply: the control port may have changed. Listen for a fresh announcement.
        ESP_LOGI(kTag, "no login reply; rediscovering in %llds", gBackoffUs / 1'000'000);
        SetPhase(Phase::kDiscovering);
        gNextAction = now + gBackoffUs;
        gBackoffUs = std::min<int64_t>(gBackoffUs * 2, 30'000'000);
      }
      break;
    case Phase::kConnected:
      if (now - gLastRx > static_cast<int64_t>(gLostS) * 1'000'000) {
        ESP_LOGW(kTag, "no data from panel for %lus; rediscovering", static_cast<unsigned long>(gLostS));
        SetPhase(Phase::kDiscovering);
        gNextAction = 0;
      } else if (now >= gNextAction) {
        SendToPanel(tylo::BuildKeepAlive(++gSeq));
        gNextAction = now + std::max<int64_t>(1, gKeepaliveS / 2) * 1'000'000;
      }
      break;
  }
}

void Task(void*) {
  gCtrlSock = OpenSocket(0, false);
  gDiscSock = OpenSocket(tylo::kDiscoveryPort, true);
  if (gCtrlSock < 0) {
    ESP_LOGE(kTag, "cannot open UDP socket");
    vTaskDelete(nullptr);
    return;
  }
  Command* cmd = nullptr;
  while (true) {
    fd_set fds;
    FD_ZERO(&fds);
    FD_SET(gCtrlSock, &fds);
    int maxfd = gCtrlSock;
    if (gDiscSock >= 0) {
      FD_SET(gDiscSock, &fds);
      maxfd = std::max(maxfd, gDiscSock);
    }
    timeval tv = {0, 100'000};
    if (select(maxfd + 1, &fds, nullptr, nullptr, &tv) > 0) {
      if (FD_ISSET(gCtrlSock, &fds)) { Receive(gCtrlSock, false); }
      if (gDiscSock >= 0 && FD_ISSET(gDiscSock, &fds)) { Receive(gDiscSock, true); }
    }
    while (xQueueReceive(gQueue, &cmd, 0) == pdTRUE) {
      Execute(*cmd);
      delete cmd;
    }
    Tick();
  }
}

}  // namespace

const char* PhaseName(Phase p) {
  switch (p) {
    case Phase::kDiscovering: return "discovering";
    case Phase::kConnecting: return "connecting";
    case Phase::kConnected: return "connected";
    case Phase::kRejected: return "rejected";
  }
  return "?";
}

void Start(ResultCallback on_result) {
  gOnResult = on_result;
  gQueue = xQueueCreate(8, sizeof(Command*));
  xTaskCreate(&Task, "panel", 6144, nullptr, 6, nullptr);
}

void Submit(const Command& cmd) {
  auto* copy = new Command(cmd);
  if (xQueueSend(gQueue, &copy, 0) != pdTRUE) {
    delete copy;
    gOnResult(cmd.id, false, "bridge is busy");
  }
}

void Snapshot(tylo::SaunaState* state, Status* status) {
  std::lock_guard<std::mutex> lock(gMutex);
  *state = gState;
  *status = gStatus;
}

uint32_t ChangeCounter() { return gChanges.load(); }

}  // namespace panel

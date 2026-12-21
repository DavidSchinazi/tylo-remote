// Keeps a session with the Tylö panel on the local network: discovery, login, keepalive, state
// tracking and commands. Runs in its own task. Mirrors python/tylo/client.py.
#pragma once

#include <cstdint>
#include <string>

#include "tylo_protocol.h"

namespace panel {

enum class Phase { kDiscovering, kConnecting, kConnected, kRejected };
const char* PhaseName(Phase p);

struct Status {
  Phase phase = Phase::kDiscovering;
  std::string ip;
  uint16_t port = 0;
  std::string last_reject;
};

enum class Op { kSetMode, kSetTemp, kSetBathTime, kSetLight, kStartFavorite, kSaveFavorite, kRefresh };

struct Command {
  std::string id;
  Op op;
  uint32_t state = 0;  // kSetMode: tylo::kStateOn/Off/Standby.
  float celsius = 0;   // kSetTemp.
  uint32_t value = 0;  // kSetBathTime minutes, kStartFavorite index.
  bool on = false;     // kSetLight.
  tylo::Favorite favorite;
};

using ResultCallback = void (*)(const std::string& id, bool ok, const char* error);

void Start(ResultCallback on_result);
// Queues a command; the result callback runs from the panel task once it was sent (or refused).
void Submit(const Command& cmd);
// Copies the current state and status.
void Snapshot(tylo::SaunaState* state, Status* status);
// Incremented whenever state or status changes; compare to detect changes.
uint32_t ChangeCounter();

}  // namespace panel

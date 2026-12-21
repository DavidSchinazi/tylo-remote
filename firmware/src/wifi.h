// Station-mode Wi-Fi with several known networks: scans, joins the strongest known one, and
// reconnects (rescanning) whenever the connection drops.
#pragma once

#include <cstdint>

namespace wifi {

void Start();
bool IsConnected();
int8_t Rssi();  // 0 when not connected.

}  // namespace wifi

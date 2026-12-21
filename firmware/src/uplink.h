// Outbound WebSocket to the tylo-remote server: sends the sauna state, runs commands, starts
// over-the-air updates. See docs/messages.md for the message format.
#pragma once

namespace uplink {

void Start();
bool IsConnected();
// Seconds the current server connection has been up, or 0.
int UptimeS();

}  // namespace uplink

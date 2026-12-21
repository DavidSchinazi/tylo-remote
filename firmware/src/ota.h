// Over-the-air updates from our own server, with rollback.
//
// The server sends {"type":"ota","url":...,"version":...}; we download the image over HTTPS with
// the device token, write it to the other app slot and reboot. The new image boots in "pending
// verify" state and only marks itself valid once it has held a server connection for a while
// (that connection is all we need to push a fix); if it crashes or never connects, the bootloader
// rolls back to the previous image on the next reset.
#pragma once

#include <string>

namespace ota {

using StatusCallback = void (*)(const char* status, const char* version, const char* detail, int progress);

void SetStatusCallback(StatusCallback cb);
// Starts an update in a background task. Ignored (with a "failed" status) if one is running.
void Start(const std::string& url, const std::string& version, int size);
// Call periodically: marks a freshly updated image valid once `server_uptime_s` is long enough,
// and reboots (rolling back) if a pending image never manages to connect.
void CheckPendingImage(int server_uptime_s);

}  // namespace ota

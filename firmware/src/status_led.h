// The ATOM Matrix's 5x5 LED grid shows status at a glance, and its button (the screen) shows
// details or reboots:
//   centre pixel   blue = joining Wi-Fi, yellow = reaching the server, green = server connected
//   corner pixels  off = no panel yet, red = panel refused login, white = connected to the panel
//   ring           orange while the sauna is heating, dim orange in standby
// Hold the button 5 s to reboot.
#pragma once

namespace status_led {

void Start();

}  // namespace status_led

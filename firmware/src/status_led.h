// The ATOM Matrix's 5x5 LED grid shows status at a glance, and its button (the screen) shows
// details or reboots:
//   centre pixel   blue = joining Wi-Fi, yellow = reaching the server, green = server connected
//   corner pixels  off = no panel yet, red = panel refused login, white = connected to the panel
//   ring           orange while the sauna is heating, dim orange in standby
// Hold the button 5 s to reboot.
#pragma once

namespace status_led {

void Start();

// Turns the LED matrix on or off (the admin's setting, sent by the server). Remembered across
// reboots. While off, a short press on the button shows the LEDs for 30 seconds.
void SetEnabled(bool on);

}  // namespace status_led

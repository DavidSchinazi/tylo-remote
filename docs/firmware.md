# The bridge firmware

ESP-IDF firmware for the M5Stack ATOM Matrix, built with PlatformIO and the
[pioarduino](https://github.com/pioarduino/platform-espressif32) platform (ESP-IDF only, no Arduino).
Other ESP32 boards work too; only the LED grid and button pins are specific to the ATOM Matrix.

## Configuration

The firmware reads `config.local.yaml` at build time (through `firmware/config_from_yaml.py`) and
compiles in:

- the server URL (`wss://<server.domain>/ws/device`, or `devices.<name>.server_url` to point a bench
  unit at `make dev` on your laptop, e.g. `ws://192.168.1.10:8780`);
- the device token, the panel PIN, the client profile and an optional fixed panel IP;
- the Wi-Fi networks. All are tried: it joins the strongest one it can see, so you can list your
  own network for testing and the installation site's network for real use.

The build picks the `devices:` entry named by `custom_tylo_device` in `platformio.ini` (default
`sauna1`). Without `config.local.yaml` it builds with `config.example.yaml`, which is fine for CI
but can't connect anywhere.

## Build, flash, test

```sh
make fw           # build
make fw-upload    # flash over USB-C
make fw-monitor   # serial log
make fw-test      # host unit tests of the protocol code against python/tests/vectors
```

The version is `firmware/VERSION` plus the git commit, e.g. `0.1.0+1a2b3c4` (`-dirty` with
uncommitted firmware changes). The server shows it, and refuses nothing based on it: bump
`VERSION` for releases you care to tell apart.

## Updating over the air

1. `make fw`, then upload `firmware/.pio/build/atom_matrix/firmware.bin` on the admin page (or
   `uv run tylo-admin fw upload firmware/.pio/build/atom_matrix/firmware.bin`).
2. Click **Install** next to the device (or `tylo-admin ota sauna1 <version>`).
3. The bridge downloads the image, reboots into it, and keeps it once it has stayed connected to
   the server for a minute. If the new image crashes or can't reach the server within 15 minutes,
   it rolls back to the previous one by itself.

Only the server can trigger an update, and the bridge only downloads from the server it is
configured for, over TLS, with its own token.

## The LED grid

| Pixel(s) | Meaning |
| --- | --- |
| Centre, blinking blue | Joining Wi-Fi |
| Centre, blinking yellow | Wi-Fi OK, reaching the server |
| Centre, steady green | Connected to the server |
| Four inner corners white | Logged in to the sauna panel |
| Four inner corners red | The panel refused the login (wrong PIN, no door switch…) |
| Four inner corners off | Looking for the panel |
| Outer ring orange | Sauna is on (dim: standby) |

Hold the button (the face of the grid) for 5 seconds to reboot.

The LEDs can be turned off from the admin page (or `tylo-admin leds sauna1 off`), e.g. where the
glow is unwelcome. The bridge remembers the setting across reboots. While they are off, a short
press on the button shows them for 30 seconds.

## Code layout

| File | What |
| --- | --- |
| `lib/tylo_proto/` | Protocol Buffers codec and Tylö messages; plain C++17, tested on the host |
| `src/panel_client.*` | Discovery, login, keepalive and commands towards the panel (UDP) |
| `src/uplink.*` | WebSocket to the server, JSON state, commands |
| `src/ota.*` | Over-the-air updates with rollback |
| `src/wifi.*` | Multi-network Wi-Fi |
| `src/status_led.*` | LED grid and button |

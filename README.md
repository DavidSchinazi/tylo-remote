# tylo-remote

Remote control for a Tylö sauna that has the local-network Wi-Fi control panel (Elite, without the
cloud option), from anywhere, in a phone-friendly web app.

The official app only works on the same network as the sauna. tylo-remote adds:

- **A bridge**: an [M5Stack ATOM Matrix](https://docs.m5stack.com/en/core/ATOM%20Matrix) (ESP32)
  on the sauna's Wi-Fi. It talks to the panel over its local UDP protocol and keeps an outbound
  WebSocket to your server, so nothing needs to be opened on the home router.
- **A server**: one small Docker container (Python, plain HTTP) that relays state and commands
  between the bridge and browsers, serves the web app, handles access links, keeps an audit log,
  and pushes firmware updates to the bridge.
- **A web app**: modelled on the layout of the official app: on/off, temperature, stop-after
  timer, light, favourites, and a read-only view of the panel's calendar. Add it to the home screen
  and it behaves like an app.

```
phone ──HTTPS──▶ your front door (TLS) ──HTTP──▶ tylo-remote container ◀──WSS── ATOM Matrix ──UDP── sauna panel
```

> This is an independent project, not affiliated with or endorsed by Tylö or Helo. Using it is at
> your own risk: a sauna is a heater. Follow the panel's own safety features (door switch etc.);
> tylo-remote never bypasses them.

## Who can do what

- **Admin**: signs in at `/admin` with the password from the config. Creates and revokes access
  links, sees who did what (audit log), uploads firmware and updates the bridge.
- **Everyone else**: gets a personal access link (`https://<your-domain>/a/<token>/`), shown as a
  QR code on the admin page. No password; the link is the key. Revoke or rotate it at any time.

## Quick start (local, no hardware)

Requires [uv](https://docs.astral.sh/uv/).

```sh
make setup   # Python deps + privacy pre-commit hook
make dev     # server + panel emulator + bridge, all local
```

Open the access link it prints. `tylo-panel-emu` emulates a panel (with a simple thermal model), so
the whole stack can be developed without a sauna. `uv run tylo --help` is a command-line client for
a real or emulated panel.

## Real deployment

1. `cp config.example.yaml config.local.yaml` and fill it in (domain, SSH target, admin password,
   device token from `uv run tylo-config gen-token`, panel PIN if any, Wi-Fi networks).
   `config.local.yaml` is gitignored and is the only file with secrets.
2. Put an HTTPS front door in front of the container: see [docs/deploy.md](docs/deploy.md).
3. `make deploy` starts the container on the server over SSH, from the image CI published.
4. `make fw-upload` flashes the ATOM Matrix over USB (once; later updates go over the air from
   the admin page).
5. Plug the ATOM Matrix in near the sauna panel: see [docs/install-checklist.md](docs/install-checklist.md).

## Repository layout

| Path | What |
| --- | --- |
| `python/tylo/` | Protocol library, CLI (`tylo`), panel emulator, Python bridge, config tool |
| `python/tylo_server/` | The server |
| `web/` | The web app (no build step) |
| `firmware/` | ESP-IDF firmware for the ATOM Matrix (PlatformIO + pioarduino) |
| `proto/tylo.proto` | Our description of the panel protocol |
| `docs/` | Protocol notes, message formats, deployment, privacy, guides |

## Documentation

- [docs/protocol.md](docs/protocol.md): the panel's local UDP protocol
- [docs/messages.md](docs/messages.md): WebSocket messages between bridge, server and browser
- [docs/deploy.md](docs/deploy.md): running the server
- [docs/firmware.md](docs/firmware.md): building, flashing and updating the bridge
- [docs/install-checklist.md](docs/install-checklist.md): installing the bridge on site
- [docs/user-guide.md](docs/user-guide.md): for the people using the app
- [docs/privacy.md](docs/privacy.md): what is stored, and where

## Not yet

- Editing the panel's calendar (it is shown read-only).
- A local mode that keeps working when the internet is down (the official app still does).

## License

Apache 2.0, see [LICENSE](LICENSE). "Tylö" and "Helo" are trademarks of their owners, used here only
to say what this works with.

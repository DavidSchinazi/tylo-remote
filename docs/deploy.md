# Running the server

The server is one Docker container that speaks **plain HTTP on port 8780**. It does not do TLS:
put it behind an HTTPS front door (nginx, Caddy, Traefik, a tunnel…) that you already run or set up
separately.

## With `make deploy`

Needs Docker with the compose plugin on the server, and SSH access to it from your machine.

1. Fill in `config.local.yaml` (copy `config.example.yaml`). `uv run tylo-config check` validates it.
2. `make deploy`. Over SSH it:
   - creates the data directory (`server.data_dir`, default `~/tylo-remote-data`), owned by your
     SSH user;
   - downloads the image that CI published for your current commit. The commit has to be on
     GitHub's `main`; if CI is still building, it waits;
   - starts the container with `restart: unless-stopped`, publishing port 8780 on
     `server.listen` (default `127.0.0.1:8780`, i.e. only reachable by the front door on the same host).
3. `make logs` follows the logs. `uv run python tools/deploy.py ps` (or any other `docker compose`
   arguments) runs against the same project.

To go back to an earlier version, `make deploy COMMIT=<commit>`. To run something CI hasn't built,
such as uncommitted changes or a fork without CI, `make deploy-local` builds your working copy on
the server.

Secrets reach the container as environment variables (`TYLO_ADMIN_PASSWORD`, `TYLO_DEVICES`). The
temporary `.deploy.env` used to pass them is deleted after each run.

## Without `make deploy`

CI builds the server image for every push to `main` and publishes it for x86-64 Linux as
`ghcr.io/davidschinazi/tylo-remote`, tagged `latest` and with the full commit hash. It contains only
the code in this repository; your settings are passed in when it starts:

```bash
docker run -d --name tylo-remote --restart unless-stopped \
  -p 127.0.0.1:8780:8780 -v tylo-remote-data:/data --env-file tylo.env \
  ghcr.io/davidschinazi/tylo-remote:latest
```

`tylo.env` holds `TYLO_PUBLIC_URL=https://<domain>`, `TYLO_ADMIN_PASSWORD=<password>` and
`TYLO_DEVICES={"sauna1": "<the bridge's token>"}`; keep it private.

## What the front door must do

- Terminate TLS for your domain and proxy everything to `http://127.0.0.1:8780`.
- **WebSockets**: allow the `Upgrade` for `/ws/client` and `/ws/device`, with an idle/read
  timeout above 60 s (the server pings every 30 s; the bridge every 20 s).
- **Headers**: pass `Host`, and set `X-Forwarded-For` and `X-Forwarded-Proto: https`. The admin
  login refuses to set its cookie over plain HTTP, and the audit log records admin logins' IP from
  `X-Forwarded-For`. The container trusts these headers from any address
  (`TYLO_FORWARDED_ALLOW_IPS`, default `*`), so don't publish port 8780 publicly.
- **Logs**: don't log request paths under `/a/`: they contain access-link tokens. Better, turn the
  access log off for the site (`access_log off;` in nginx): the audit log already records who did
  what. The container itself logs no requests or connections.
- **Uploads**: allow request bodies of at least 4 MB on `/admin/firmware` (firmware images are ~1 MB).
- **Reloads and restarts** (nginx): the bridge's WebSocket never closes on its own, so after a
  reload the old worker holding it lingers indefinitely with the old config, and a stop waits for
  it until Docker or systemd kills nginx. Set `worker_shutdown_timeout 5s;` at the top level of
  `nginx.conf`: nginx then closes leftover connections 5 s after a reload or stop, and the bridge
  and the app reconnect by themselves within about 10 s.

A minimal nginx example:

```nginx
location / {
    proxy_pass http://127.0.0.1:8780;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;  # map $http_upgrade -> "upgrade" / "close"
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_read_timeout 300s;
    client_max_body_size 4m;
}
location /a/ {
    access_log off;
    proxy_pass http://127.0.0.1:8780;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
}
```

## Data

Everything lives in the data directory as plain files you can read and edit:

- `state.yaml`: access links (with their tokens), uploaded firmware, per-device settings
  (`devices: {sauna1: {leds: false}}`) and the cookie-signing secret.
  Edits are picked up within seconds; if an edit doesn't parse, the server keeps the previous
  version and shows the error on the admin page. Changing `cookie_secret` signs out the admin.
- `audit/YYYY-MM.jsonl`: one JSON line per event (logins, commands, link changes, updates).
- `firmware/*.bin`: uploaded firmware images.

Back it up by copying the directory.

## Admin from the command line

`uv run tylo-admin --url https://<domain> status` (password from `config.local.yaml` or prompted).
Subcommands: `link add|qr|revoke|rotate <label>`, `fw upload <file>`, `ota <device> <version>`.

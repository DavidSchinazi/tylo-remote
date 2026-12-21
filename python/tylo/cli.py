"""`tylo`: talk to a Tylö Elite panel (or the emulator) on the local network.

Examples:
  tylo discover
  tylo status
  tylo watch
  tylo heat on            # also: off, standby
  tylo set-temp 80
  tylo bath-time 90
  tylo light on
  tylo favorite 0
  tylo raw-dump --record capture.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time

from . import messages as m
from .client import TyloClient, _Proto, _udp_socket


async def _discover(args: argparse.Namespace) -> int:
    loop = asyncio.get_running_loop()
    found: dict[str, tuple[m.Announcement, str]] = {}

    def on_datagram(data: bytes, addr: tuple[str, int]) -> None:
        ann = m.Announcement.parse(data)
        if ann and ann.system_id not in found:
            found[ann.system_id] = (ann, addr[0])
            print(
                json.dumps(
                    {
                        "ip": addr[0],
                        "port": ann.port,
                        "system_id": ann.system_id,
                        "name": ann.name,
                        "brand": ann.brand,
                        "board_type": ann.board_type,
                        "clear_text_login": ann.clear_text_login,
                    }
                )
            )

    transports = []
    try:
        t, _ = await loop.create_datagram_endpoint(lambda: _Proto(on_datagram), sock=_udp_socket(m.DISCOVERY_PORT, reuse=True))
        transports.append(t)
    except OSError as e:
        print(f"warning: cannot listen on {m.DISCOVERY_PORT}: {e}", file=sys.stderr)
    req, _ = await loop.create_datagram_endpoint(lambda: _Proto(on_datagram), sock=_udp_socket())
    transports.append(req)
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        req.sendto(m.announcement_request(), (args.host or "255.255.255.255", m.ANNOUNCE_REQUEST_PORT))
        await asyncio.sleep(1)
    for t in transports:
        t.close()
    if not found:
        print("no panel found", file=sys.stderr)
        return 1
    return 0


async def _with_client(args: argparse.Namespace, action) -> int:
    client = TyloClient(host=args.host, pin=args.pin, system_id=args.system_id, profile=args.profile)
    if args.raw:
        client.on_raw = lambda d, data, addr: print(f"{d} {addr[0]}:{addr[1]} {data.hex()}", file=sys.stderr)
    await client.start()
    try:
        deadline = time.monotonic() + args.timeout
        while not client.connected:
            if client.status.phase == "rejected":
                print(f"login rejected: {client.status.last_reject}", file=sys.stderr)
                return 2
            if time.monotonic() > deadline:
                print(f"could not connect (phase: {client.status.phase})", file=sys.stderr)
                return 1
            await asyncio.sleep(0.1)
        await asyncio.sleep(1.0)  # Let the full state arrive.
        return await action(client)
    finally:
        await client.stop()


def _print_state(client: TyloClient) -> None:
    print(json.dumps(client.state.to_json(), indent=2, ensure_ascii=False))


async def _status(client: TyloClient) -> int:
    _print_state(client)
    return 0


async def _watch(client: TyloClient) -> int:
    _print_state(client)
    client.on_state = lambda s: print(json.dumps(s, ensure_ascii=False))
    client.on_status = lambda s: print(json.dumps({"status": s}), file=sys.stderr)
    await asyncio.Event().wait()
    return 0


def _command(fn):
    async def run(client: TyloClient) -> int:
        fn(client)
        await asyncio.sleep(2.0)
        _print_state(client)
        return 0

    return run


async def _raw_dump(args: argparse.Namespace) -> int:
    """Listens on the discovery port and prints every datagram; optionally records them."""
    loop = asyncio.get_running_loop()
    out = open(args.record, "a") if args.record else None  # noqa: SIM115

    def on_datagram(data: bytes, addr: tuple[str, int]) -> None:
        line = {"t": time.time(), "peer": f"{addr[0]}:{addr[1]}", "hex": data.hex()}
        ann = m.Announcement.parse(data)
        if ann:
            line["announcement"] = {"system_id": ann.system_id, "port": ann.port, "name": ann.name}
        print(json.dumps(line))
        if out:
            out.write(json.dumps(line) + "\n")
            out.flush()

    await loop.create_datagram_endpoint(lambda: _Proto(on_datagram), sock=_udp_socket(m.DISCOVERY_PORT, reuse=True))
    await asyncio.Event().wait()
    return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="tylo", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", help="panel IP (default: discover by broadcast)")
    p.add_argument("--pin", help="panel PIN, if it has one")
    p.add_argument("--system-id", help="only talk to the panel with this UUID")
    p.add_argument(
        "--profile", type=int, default=m.PROFILE_SMART_PHONE_APP, help="client profile (20 = phone app, 30 = home automation)"
    )
    p.add_argument("--timeout", type=float, default=10, help="seconds to wait for discovery or login")
    p.add_argument("--raw", action="store_true", help="print every datagram in hex to stderr")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover", help="list panels on the network")
    sub.add_parser("status", help="log in and print the state")
    sub.add_parser("watch", help="log in and print state changes")
    sp = sub.add_parser("heat", help="switch the sauna on, off or to standby")
    sp.add_argument("mode", choices=["on", "off", "standby"])
    sp = sub.add_parser("set-temp", help="set the target temperature in °C")
    sp.add_argument("celsius", type=float)
    sp = sub.add_parser("bath-time", help="set 'stop after' in minutes")
    sp.add_argument("minutes", type=int)
    sp = sub.add_parser("light", help="switch the light")
    sp.add_argument("state", choices=["on", "off"])
    sp = sub.add_parser("favorite", help="start favorite by index (0-7)")
    sp.add_argument("index", type=int)
    sp = sub.add_parser("raw-dump", help="print every datagram arriving on the discovery port")
    sp.add_argument("--record", help="also append them to this JSON-lines file")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(asctime)s %(name)s %(message)s")

    actions = {
        "status": _status,
        "watch": _watch,
        "heat": _command(lambda c: c.set_mode(args.mode) if hasattr(args, "mode") else None),
        "set-temp": _command(lambda c: c.set_temperature(args.celsius)),
        "bath-time": _command(lambda c: c.set_bath_time(args.minutes)),
        "light": _command(lambda c: c.set_light(args.state == "on")),
        "favorite": _command(lambda c: c.start_favorite(args.index)),
    }
    try:
        if args.cmd == "discover":
            rc = asyncio.run(_discover(args))
        elif args.cmd == "raw-dump":
            rc = asyncio.run(_raw_dump(args))
        else:
            rc = asyncio.run(_with_client(args, actions[args.cmd]))
    except KeyboardInterrupt:
        rc = 130
    sys.exit(rc)


if __name__ == "__main__":
    main()

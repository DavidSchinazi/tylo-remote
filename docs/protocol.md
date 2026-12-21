# The panel's local protocol

This is our own description of how a Tylö Elite Wi-Fi panel talks to apps on the local network,
written for interoperability. Field numbers are in [proto/tylo.proto](../proto/tylo.proto); this page
describes behaviour. It covers what tylo-remote uses and has been checked against an emulator built
from the same understanding. Corrections from real-panel captures are welcome (scrub the system ID
and name first).

## Transport

- UDP over IPv4. Each datagram carries exactly one Protocol Buffers (proto2) message: no length
  prefix, no framing, no encryption, no authentication beyond the optional PIN.
- Text fields are `repeated uint32` holding UTF-16 code units, sent unpacked. Accept packed too.
- Temperatures are in ninths of a degree Celsius: 80 °C is 720. Convert with `round(v / 9, 1)`.
- Durations are minutes. Times are milliseconds since 2000-01-01 00:00 in the panel's local time.

## Discovery

- The panel broadcasts an **Announcement** to UDP port **54377** every few seconds. It carries the
  system ID (a UUID string), the **control port** the panel listens on (it changes when the panel
  restarts), the brand, board type and the system's name.
- A client that misses broadcasts can send an **AnnouncementRequest** to port **54378**, broadcast or
  unicast to the panel's IP, and the panel answers with an Announcement to the sender.
- Announcements use small field numbers (1–7) and session messages use 1000+ and 2000+, so a client
  can tell them apart by parsing.

## Session

All session traffic goes between the client's socket and the panel's control port. Requests are
wrapped in an `ExternalToSauna` message and replies in `SaunaToExternal`. Each has exactly one field
set.

1. **Login.** The client sends `connect_request` with a profile (20 = phone app, what the official
   app uses; 30 = home automation), the PIN if the panel has one, and a name and version for itself.
   Setting `understands_door_switch_reject` tells the panel we can handle the "no door switch" answer.
2. The panel answers `connect_reply` with a status:
   - 10: accepted. The reply also has the keepalive timeout and the "connection lost" timeout, in
     seconds, the system name and the board type.
   - 20: wrong PIN.
   - 21: incompatible client.
   - 22: rejected (for example, too many clients).
   - 23: the sauna has no door switch. In many countries remote start is only allowed with one,
     so the panel refuses remote clients without it.
3. **Keepalive.** The client sends `keep_alive` with an increasing sequence number about every half
   keepalive timeout. The panel echoes it. If the panel hears nothing for its timeout, it drops the
   session; if the client hears nothing for the lost timeout, it should discover the panel again.
4. **State.** After login, the client sends `general_command` 3 ("send everything"). The panel
   answers with a burst of messages: integer and boolean values, user settings, the current
   temperature, sauna state, the 8 favourites, the calendar programs and any errors. After that the
   panel pushes each change as it happens.
5. If the panel no longer knows the client (for example after the panel restarted), it answers any
   message with `no_connection`. The client logs in again.

## State values (panel to client)

`integer_value` and `boolean_value` carry a key and a value:

| Key | Meaning |
| --- | --- |
| integer 10 | Target temperature |
| integer 13 / 14 | Lowest / highest allowed target temperature |
| integer 17 | Bath time ("stop after"), minutes |
| integer 18 | Longest allowed bath time |
| integer 22 | Minutes left in the current bath |
| integer 23 | Minutes until a start is allowed again |
| boolean 10 | Light on |
| boolean 15 | Door switch connected |

Other messages: `user_settings` (temperature unit: 10 Celsius, 11 Fahrenheit; the values on the wire
are always Celsius ninths), `presented_value` (current temperature), `sauna_state` (10 off, 11 on,
12 standby, plus the panel's clock), `favorite` (index 0–7, valid, name, temperature, bath time,
light), `calendar_program` (see below) and `error` (index, code, time raised, acknowledged).

## Commands (client to panel)

| Command | Message |
| --- | --- |
| Turn on / off / standby | `sauna_state` with 11 / 10 / 12 |
| Set target temperature | `integer_value` key 10 |
| Set bath time | `integer_value` key 14 |
| Start favourite *n* | `integer_value` key 16, value *n* |
| Light | `boolean_value` key 10 |
| Save favourite | `favorite` with all fields |

The panel answers a command by pushing the changed values, not with an explicit acknowledgement.
A command the panel refuses (for example, turning on without a door switch) shows up as no change,
or as an error.

## Calendar

Programs have an index: 0 is the one-off delayed start, 1–21 are dated programs, and 22–63 are
weekly programs, 6 per weekday starting with Monday. Each has an activation time, bath time,
temperature, whether it is weekly, whether the time means "start at" (1) or "ready at" (2), whether
it starts in standby, and an optional favourite (100 means none). tylo-remote shows these but does
not edit them yet.

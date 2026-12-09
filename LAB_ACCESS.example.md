# Lab access (template)

Copy this file to `LAB_ACCESS.local.md` in the root of your checkout and fill it in. `*.local.md` is ignored by git:
the real file must never be committed. It tells a person or a coding agent how to reach the machines.

All machines sit in one LAN. Login: SSH key from <this PC>. Users have passwordless sudo, or are root.

| Role | Host name | Address | Login | Notes |
|---|---|---|---|---|
| RTSP sender (Linux PC, wired) | | | | interface to use; services that must not be stopped |
| Raspberry Pi 5 + Hailo-8L | | | | |
| Raspberry Pi 5 + Hailo-10H | | | | how to power-cycle it (smart plug, ask the owner, ...) |
| Rubik Pi 3 | | | | |
| RB5 Gen2 | | | | |

## Sender

- How to start and stop it, where the prepared clips are, network caveats.

## Boards

- What is already installed and where (leave it untouched).
- Where earlier builds, toolchains or downloads can be found, if they may be reused.

## Ask the owner before

- ...

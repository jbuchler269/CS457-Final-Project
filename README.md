# Cipher Clash - CS 457 Final Project

Cipher Clash is a two-player, turn-based terminal game built with Python's standard library. Players decrypt Caesar, Atbash, and substitution ciphers by guessing letters or complete phrases. A TCP server owns the puzzle, scores, and turn order; clients render authoritative snapshots.

## Requirements and CML network

- Python 3 on the server and both clients; no third-party Python packages.
- Three reachable CML nodes and the configured one-router topology.
- TCP port `8080` reachable from each client; `server.buchler.edu` resolves to `192.168.20.100`.
- Git is needed only if cloning or pulling the repository.

| Node | Subnet / address | R1 gateway |
| --- | --- | --- |
| `jb-Client1` | A: `192.168.10.0/24`; observed DHCP lease `192.168.10.2` | Gi0/1: `192.168.10.1` |
| `jb-Client2` | B: `192.168.11.0/24`; observed DHCP lease `192.168.11.2` | Gi0/2: `192.168.11.1` |
| `jb-Server` | C: static `192.168.20.100/24` | Gi0/3: `192.168.20.1` |

R1 routes its connected subnets, provides DHCP to the clients, and serves the configured DNS mapping. Import [the existing topology](docs/sprint_4_topology.yaml) and use [the Sprint 4 network report](docs/sprint_4_network_report.md) to verify the expected addresses, routes, DHCP leases, and DNS response. The exported startup configuration is minimal: a fresh lab boot also needs runtime IP, DHCP, DNS, and routing configuration. Keep an already configured lab running for the recording.

## Setup and execution

Run these commands in each **CML node's console**, not an unrouted Windows terminal. From the node's home directory:

```sh
git clone https://github.com/jbuchler269/CS457-Final-Project.git
cd CS457-Final-Project
cd docs
python3 --version
```

For an existing clone, run `git pull --ff-only origin main` from the repository directory instead of cloning again. If Python is absent on Alpine, install it with `sudo apk add --no-cache python3` after DNS and external package access work.

Start the server on `jb-Server`:

```sh
python3 server.py -p 8080
```

Start Client 1 first and wait for `LOBBY_WAIT`:

```sh
python3 client.py -i server.buchler.edu -p 8080 -a alice
```

Then start Client 2:

```sh
python3 client.py -i server.buchler.edu -p 8080 -a bob
```

Starting Alice first assigns her `PLAYER_1`; Bob becomes `PLAYER_2`. Keep `client.py`, `server.py`, and `protocol.py` together in `docs`.

### CLI flags

| Program | Flag | Meaning |
| --- | --- | --- |
| Both | `-p`, `--port` | Required TCP port, integer `1024` through `65535` |
| Server | `--host` | Bind address; default `0.0.0.0` |
| Server | `--grace-period` | Positive reconnect grace in seconds; default `60` |
| Server | `--heartbeat-timeout` | Positive peer-silence timeout in seconds; default `30` |
| Client | `-i`, `--hostname` | Required server hostname or IPv4 address |
| Client | `-a`, `--alias` | Stable alias; prompted if omitted. Use 1-32 ASCII letters, digits, underscores, or hyphens |

Run either program with `--help` for its usage.

## Gameplay and reconnection

Enter an entire command on one line:

| Command | Result |
| --- | --- |
| `l C` | Guess one letter; a correct, previously unrevealed letter earns 2 points |
| `p COMPUTER NETWORKS` | Guess a complete phrase; a correct phrase earns 10 points |
| `q` | Intentionally forfeit; this is **not** the reconnect demonstration |
| Ctrl+C | Close the client without forfeiting; rerun with the same alias to reconnect |

Correct guesses retain the turn; incorrect guesses switch it. Invalid moves are rejected without changing scores or consuming the turn. Revealing the whole phrase by letters adds a 5-point completion bonus. The first player to reach 15 points or decrypt three messages wins. If all three puzzles are completed without an earlier victory, the higher score wins, or equal scores draw.

When a player drops during a match, the server logs `TEMPORARILY_DISCONNECTED`, pauses moves, and preserves the mask, scores, round, and active turn in memory. Reconnect with the same hostname, port, and alias within 60 seconds of server detection. Both players receive `STATE_RESUME`; the returning socket replaces the old connection without starting another game.

Ctrl+C normally produces TCP FIN/EOF, not a reset exception. Reset, broken-pipe, and heartbeat-timeout failures enter the same preservation path. Packet loss is initially handled by TCP retransmission; it does not automatically mean the player has disconnected. Clients send `PING` every five seconds, and 30 seconds without peer traffic triggers drop detection. A one-second socket timeout is a polling interval, not an immediate disconnect.

An expired grace period ends the match with `RECONNECT_TIMEOUT`. Recovery is in memory only: restarting the server loses active sessions. Alias-based reattachment is intended for the trusted CML lab, not authenticated public deployment.

## Repository layout and submission

| File | Purpose |
| --- | --- |
| `docs/client.py`, `docs/server.py`, `docs/protocol.py` | Complete application and shared newline-delimited JSON framing |
| [docs/sprint_0_sow.md](docs/sprint_0_sow.md) | Original Sprint 0 proposal, renamed in place; later plans are superseded by the final specs |
| [docs/sprint_1_protocol.md](docs/sprint_1_protocol.md) | Final wire protocol, message schemas, validation, and recovery handshake |
| [docs/sprint_1_fsm.md](docs/sprint_1_fsm.md) | Final game/session state transitions |
| [docs/sprint_2_concurrency.md](docs/sprint_2_concurrency.md) | Threading, locks, state isolation, and game rules |
| [docs/sprint_4_topology.yaml](docs/sprint_4_topology.yaml) | Existing one-router CML export, unchanged |
| [docs/sprint_4_network_report.md](docs/sprint_4_network_report.md) | Existing network deployment documentation, unchanged |
| [docs/sprint_5_report.pdf](docs/sprint_5_report.pdf) | Combined impairment/reconnection and architectural retrospective report |
| [docs/sprint_5_degraded_network.pcap](docs/sprint_5_degraded_network.pcap) | Actual impaired CML gameplay and reconnect capture |
| [docs/sprint_5_demo_slides.pptx](docs/sprint_5_demo_slides.pptx) | Architecture presentation with speaker notes and live-demo cues |
| [docs/sprint_5_demo_script.txt](docs/sprint_5_demo_script.txt) | Verbatim own-voice narration, timing guide, and console actions |

The original Sprint 0 proposal and `docs/ai_prompting_constraint_strategy.md` retain historical planning material. Use the final protocol/FSM/concurrency documents above for implemented behavior; the runtime is Cipher Clash on one router, not a coordinate-grid game or four-byte length-prefixed protocol.

The verified server-link condition was enabled at **100 ms latency, 20 ms jitter, and 10% loss**. The report embeds real CML/Wireshark evidence and console logs; the PCAP contains retransmissions, duplicate ACKs, out-of-order segments, and measured acknowledgment delays.

**Remaining student deliverable:** record your own voice and submit `sprint_5_video_walkthrough.mp4`, or add a direct playable video URL here. Required format: 1920x1080, 30 fps, H.264/AVC with `yuv420p`, AAC stereo at 128 or 160 kbps, maximum ten minutes, approximately five minutes each for networking and live gameplay. No AI text-to-speech. Use Git LFS or a playable link if the file exceeds GitHub's ordinary file limit.

Merge/push the final artifacts to the public repository, then submit **https://github.com/jbuchler269/CS457-Final-Project** on Canvas. A prepared branch or local recording alone is not the final submission.
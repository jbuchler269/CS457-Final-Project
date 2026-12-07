# Cipher Clash - Final Concurrency and Game Behavior

Updated for Sprint 5; this describes the existing implementation rather than the original coordinate-grid/length-prefix draft.

## Why threads

The server uses blocking sockets and a dedicated `threading.Thread` for each accepted connection. The main thread accepts new sockets; a maintenance thread checks heartbeat and reconnect deadlines every approximately 250 ms. The inactive player is still read continuously, so that player's EOF, PING, or reconnect is not postponed until its turn.

Python socket operations release the GIL while waiting for network I/O. This model keeps a small two-player lab implementation easy to inspect and separates connection parsing from game state. It is not a CPU-parallel cipher-solving architecture.

Each client also separates console input into a daemon thread from the main network receive/heartbeat loop. A shared client lock protects its latest snapshot and writes, allowing the board to update while `input()` waits.

| Trade-off | Threads used here | Selectors alternative |
| --- | --- | --- |
| Resource overhead | Thread stack and scheduler/context-switch costs per socket | One event loop can service many sockets with lower thread overhead |
| Parsing | One persistent `MessageReader` byte buffer per connection | Still needs a persistent buffer per socket |
| Synchronization | Registry and per-room reentrant locks | A single event loop can serialize mutations, but requires careful callback ownership |
| Slow outbound peer | Blocking `sendall()` may stall a room while its lock is held | Nonblocking writes with outbound queues avoid blocking the loop |
| Complexity | Straightforward receive/error paths and thread debugging | Must implement partial writes, readiness registration, queues, and timers |
| Scaling | Suitable for the small lab; worker count is not capped | Better candidate for many simultaneous rooms, with explicit backpressure |

The listen backlog is 32, not a hard limit on active clients. Production-scale work would add connection limits, queued writes, and resource metrics instead of claiming unlimited scalability.

## Shared state and locking

| Owner | Protected resources |
| --- | --- |
| `Server.lock` (`RLock`) | Alias registry, waiting-player slot, room set, accepted-connection set, worker list |
| `CipherGameSession.lock` (`RLock`) | Puzzle/revealed letters, scores, decrypted counts, active turn, version, activity flag, player socket references and deadlines |
| Client `Lock` | Latest snapshot, local turn gating, and sends from console/heartbeat paths |

Registration and maintenance acquire **registry lock before room lock** when both are needed. Normal move, snapshot, send-failure, and room-disconnect paths take the room lock without subsequently acquiring the registry lock. Worker cleanup finishes room work before taking the registry lock. This avoids a reversed-order deadlock.

`RLock` permits nested operations such as a locked broadcast encountering a write failure and calling the same room's disconnect path. State mutation and each authoritative broadcast occur under the room lock, preventing simultaneous guesses or partial state changes. Every room owns separate game fields; aliases map to their room rather than sharing one global board.

Broadcasts currently perform blocking network sends under the room lock. During registration/resume the registry lock can also remain held. The one-second socket timeout bounds a stalled send, but a slow peer can delay room updates or briefly block other registrations. Per-client outbound queues would improve this without weakening state ordering.

## Connection lifetime and state preservation

- Each worker owns its socket and persistent newline-JSON receive buffer; TCP fragmentation/coalescing does not lose messages.
- A waiting alias disconnect is removed from the lobby.
- A matched player's EOF/reset/write failure detaches only that socket, records a 60-second grace deadline, logs preserved state, and pauses the room.
- Clients send PING every five seconds. Thirty seconds without peer traffic triggers heartbeat drop detection; monotonic clocks avoid wall-clock changes affecting deadlines.
- Reconnecting the same alias checks expiry and replaces the socket. Both clients receive STATE_RESUME, with identical game fields and their own role/turn flags.
- Every operation checks socket object identity before detaching a player. A stale worker cannot remove the reconnected player's new socket.
- Expiry or intentional `q` produces GAME_OVER. Maintenance then releases ended sessions and aliases; the accept loop stays alive.

## Game behavior and ordering

The server, not the client, validates the sender's role, active turn, state version, pause status, and guess shape. Invalid input returns ERROR and a current snapshot without consuming the turn. A valid correct guess retains the turn; an incorrect guess switches it.

Correct new letters earn 2 points, completing a phrase by letters adds 5, and a correct full phrase earns 10. First to 15 points or three decryptions wins; otherwise the third completed puzzle ends on score/tie. The authoritative mask, scores, round, and turn are broadcast together.

Each accepted move and disconnect/resume advances `state_version`. This rejects a move based on an older snapshot while preserving turn/score during recovery. Client-specific `your_turn` is false whenever the game is paused.

## Libraries and boundaries

| Standard library | Purpose |
| --- | --- |
| `socket` | TCP bind/accept/connect, DNS resolution, timeouts, reads/writes |
| `threading` | Connection/maintenance/input threads, locks, stop events |
| `json` | Structured newline-framed message serialization and parsing |
| `argparse` | CLI configuration and explicit port/timeout validation |
| `logging` | Server connection, failure, preservation, resume, and result evidence |
| `time` | Monotonic heartbeat/deadline measurements |
| `re` | Stable alias validation |
| `uuid` | Per-room session identifiers |

`selectors`, `struct`, and third-party game libraries are not used. Sessions are not durable across server restart, and aliases do not authenticate users. See [the final protocol](sprint_1_protocol.md), [FSM](sprint_1_fsm.md), and [Sprint 5 report](sprint_5_report.pdf) for schemas, observed recovery, and the retrospective.

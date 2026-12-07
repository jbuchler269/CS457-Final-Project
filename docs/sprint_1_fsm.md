# Cipher Clash - Final Game and Session FSM

Updated for Sprint 5 to describe the implemented cipher game and stateful reconnection. State names below are conceptual; the implementation uses `game_active`, `active_turn`, socket references, and reconnect deadlines rather than a single enum.

## Per-match state diagram

```mermaid
stateDiagram-v2
    [*] --> LOBBY_WAIT: First alias connects
    LOBBY_WAIT --> ACTIVE_P1: Second alias connects / GAME_START and STATE_UPDATE
    LOBBY_WAIT --> [*]: Waiting client disconnects / remove lobby entry

    ACTIVE_P1 --> ACTIVE_P1: Correct nonterminal guess or rejected move
    ACTIVE_P2 --> ACTIVE_P2: Correct nonterminal guess or rejected move
    ACTIVE_P1 --> ACTIVE_P2: Incorrect guess
    ACTIVE_P2 --> ACTIVE_P1: Incorrect guess

    ACTIVE_P1 --> PAUSED: EOF, reset, send failure, or peer timeout
    ACTIVE_P2 --> PAUSED: EOF, reset, send failure, or peer timeout
    PAUSED --> PAUSED: One player still disconnected
    PAUSED --> ACTIVE_P1: Both connected / STATE_RESUME / saved turn P1
    PAUSED --> ACTIVE_P2: Both connected / STATE_RESUME / saved turn P2
    PAUSED --> GAME_OVER: Reconnect deadline expires

    ACTIVE_P1 --> GAME_OVER: Victory, last puzzle completed, or explicit quit
    ACTIVE_P2 --> GAME_OVER: Victory, last puzzle completed, or explicit quit
    PAUSED --> GAME_OVER: Connected player explicitly quits
    GAME_OVER --> [*]: Broadcast result / close sockets / registry cleanup
```

The listening server remains running independently and can pair new aliases into other rooms. A game ending does not terminate the listener.

## States and invariants

| State | Behavior and transitions |
| --- | --- |
| `LOBBY_WAIT` | First alias waits for an opponent. PING/PONG remains active. A lobby disconnect removes the waiting alias; there is no started game to preserve |
| `ACTIVE_P1` / `ACTIVE_P2` | Both sockets are attached and the saved role owns the turn. The server validates identity, version, and guess before modifying state |
| `PAUSED` | At least one socket is absent. Preserve the puzzle/mask, scores, decrypted counts, round, and active turn; reject moves until both are back |
| `GAME_OVER` | Set `game_active=false`, send final snapshot/winner/reason to reachable clients, and close sockets. Maintenance removes finished room/alias entries |

An invalid or out-of-turn move yields `ERROR` and a fresh snapshot to its sender. It does not alter the turn, score, revealed letters, or state version. A valid incorrect guess changes the turn and advances the version. A valid correct guess updates progress/score, advances the version, and retains the turn.

## Puzzle, score, and terminal transitions

- Round 1: Caesar shift +3, `COMPUTER NETWORKS`.
- Round 2: Atbash, `SOCKET PROGRAMMING`.
- Round 3: QWERTY-key substitution, `CIPHER CLASH`.
- A correct new letter earns 2 points. Revealing the complete phrase by letters adds 5 points.
- A correct complete phrase earns 10 points. Either completion increments the player's decrypted count.
- First to at least 15 points or three decryptions transitions to `GAME_OVER / VICTORY`.
- A nonterminal completion advances the puzzle while retaining the active player.
- Completing the third puzzle without an earlier victory produces `ROUNDS_COMPLETE`: higher score wins; equal scores draw.
- `q` sends `DISCONNECT` and immediately ends an active game with `USER_QUIT`; the opponent wins.

Thus a 16-2 result can end in round 1. Three rounds are not mandatory if the score threshold is already reached.

## Disconnect and recovery transitions

Transport EOF, `ConnectionResetError`, `BrokenPipeError`, and 30 seconds of peer silence trigger the temporary-disconnect path, not immediate forfeit. One-second socket polling timeouts alone do not change the FSM.

Each missing player gets its own deadline, default 60 seconds from server detection. Disconnect advances the lifecycle version and publishes `paused=true`. The active role and all game progress stay unchanged.

A same-alias `CONNECT` before expiry replaces that player's socket and broadcasts `STATE_RESUME` to both clients. The version advances again, but the saved game fields do not reset. An old worker's socket identity cannot overwrite or detach the new socket.

If another player is still missing, the resumed snapshot remains paused. At the first expired deadline the match ends with `RECONNECT_TIMEOUT`; one connected player wins, or no connected player yields a null winner. After completion/expiry, aliases may join a new game but cannot restore the ended one.

## Observed CML transition proof

For room `2b505477a8f4`, frames 138/139 show mask `CO______ ____O___`, scores 2-2, round 1, PLAYER_1 active, version 4. Alice's FIN is frame 159; Bob's paused update is frame 160, version 5. A new Alice connection carries `CONNECT` in frame 182. Frames 184/185 send both players `STATE_RESUME`, version 6, preserving the game fields. Post-resume guesses finish at 16-2 in frames 252/253.

See [the combined report](sprint_5_report.pdf) and [raw impaired trace](sprint_5_degraded_network.pcap). Server restart is outside this FSM's recovery guarantee: state is in memory only.

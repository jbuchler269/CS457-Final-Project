# Cipher Clash - Final Application Protocol

This is the final specification for `client.py`, `server.py`, and `protocol.py`, updated for Sprint 5. It supersedes the earlier length-prefixed, coordinate-grid draft without retaining a duplicate specification.

## Transport and framing

- IPv4 TCP; the CML service is `server.buchler.edu:8080` (`192.168.20.100`).
- Each message is one UTF-8 JSON object followed by a newline byte (`0x0A`).
- The maximum JSON frame is 65,536 bytes, excluding the terminating newline.
- `msg_type` must be a string. There is no universal `timestamp` field or outer `payload` wrapper; individual schemas define their fields.
- The encoder uses `json.dumps(..., ensure_ascii=True, allow_nan=False)` and `sendall()`.

TCP supplies an ordered byte stream, not application message boundaries. `MessageReader` retains a per-socket byte buffer across receive calls and one-second socket timeouts. It extracts one newline-terminated frame and preserves any following frames. JSON/UTF-8 decoding occurs only after a complete frame is assembled. This handles fragmentation, coalescing, and split UTF-8 characters.

Two messages can arrive in one TCP read:

```text
{"msg_type":"PING"}\n{"msg_type":"PING"}\n
```

Here `\n` denotes the actual newline byte, not the two literal characters. Newlines inside JSON strings are escaped by the serializer.

Clean EOF with an empty buffer returns `None`. EOF in a partial frame, malformed UTF-8/JSON, an oversized frame, or a missing/non-string `msg_type` raises `ProtocolError`. The server logs the error, attempts an `ERROR` response, and closes that connection; an active player then enters the normal reconnect-preservation path. A schema-invalid move instead receives `ERROR` plus a fresh snapshot without consuming the turn.

## Connection and message schemas

The first complete frame must be `CONNECT`, within ten seconds. An alias is 1-32 ASCII letters, digits, underscores, or hyphens. The socket worker binds that alias to its server-assigned role; the client cannot select another player's role.

### CONNECT - client to server

```json
{"msg_type":"CONNECT","alias":"alice","client_version":"2.0"}
```

`alias` is required; `client_version` is sent by this client but is not currently validated. A new alias joins the lobby. An alias belonging to a disconnected, unexpired active match reattaches to that match. An alias already connected or waiting is rejected. Once a session ends or expires, the alias can join a new match.

### Lobby and game start - server to client

```json
{"msg_type":"LOBBY_WAIT","alias":"alice","message":"Waiting for an opponent."}
```

```json
{"msg_type":"GAME_START","player_id":"PLAYER_1","alias":"alice","session_id":"2b505477a8f4","message":"Connected as PLAYER_1."}
```

The first waiting player becomes `PLAYER_1`, the next becomes `PLAYER_2`. Each receives its own `GAME_START`, followed by an authoritative `STATE_UPDATE`. This is a cipher game: roles are not X/O grid symbols.

### MOVE - client to server

```json
{"msg_type":"MOVE","player_id":"PLAYER_1","state_version":6,"payload":{"action":"guess_letter","value":"M"}}
```

```json
{"msg_type":"MOVE","player_id":"PLAYER_1","state_version":8,"payload":{"action":"guess_phrase","value":"COMPUTER NETWORKS"}}
```

The server requires both players connected, the sender's assigned role to equal `player_id` and `active_turn`, and an integer `state_version` equal to the current version. Boolean values are not valid versions. `payload` must be an object containing a string `value`; `action` is `guess_letter` or `guess_phrase`. Values are stripped and uppercased.

Letters must be one ASCII A-Z character and not already revealed. Phrases must not be empty. Rejected moves produce `ERROR` and a current snapshot to the sender, with no score, turn, or version change. Valid correct guesses retain the turn; valid incorrect guesses switch it. Every accepted move advances the version.

### STATE_UPDATE / STATE_RESUME - server to both clients

Both use the same complete, client-specific snapshot schema. This example reproduces the observed resumed state:

```json
{
  "msg_type": "STATE_RESUME",
  "session_id": "2b505477a8f4",
  "player_id": "PLAYER_1",
  "alias": "alice",
  "ciphertext": "FRPSXWHU QHWZRUNV",
  "hint": "Classic Caesar Cipher (Fixed Shift +3)",
  "masked_text": "CO______ ____O___",
  "revealed_letters": [" ", "C", "O"],
  "scores": {"PLAYER_1": 2, "PLAYER_2": 2},
  "decrypted_count": {"PLAYER_1": 0, "PLAYER_2": 0},
  "active_turn": "PLAYER_1",
  "round": 1,
  "state_version": 6,
  "paused": false,
  "your_turn": true,
  "player_status": {"PLAYER_1": "CONNECTED", "PLAYER_2": "CONNECTED"},
  "message": "alice reconnected; authoritative state resumed."
}
```

Bob's snapshot describes the same game but has `alias=bob`, `player_id=PLAYER_2`, and `your_turn=false`. The plaintext answer is not transmitted before it is revealed through play.

The disconnect notification is a `STATE_UPDATE` with `paused=true`, both `your_turn` values false, and the missing player's status `TEMPORARILY_DISCONNECTED`. Disconnect and reconnect events also advance `state_version`; game progress remains unchanged. If both players dropped, reconnecting only one does not unpause the game.

### Heartbeats, errors, explicit quit, and completion

| Direction | Message | Semantics |
| --- | --- | --- |
| Client -> server | `{"msg_type":"PING"}` | Sent every five seconds |
| Server -> client | `{"msg_type":"PONG"}` | Confirms the service is responsive; not rendered as gameplay |
| Server -> client | `{"msg_type":"ERROR","message":"Guess one ASCII letter A-Z."}` | Explicit validation/protocol feedback |
| Client -> server | `{"msg_type":"DISCONNECT"}` | The `q` command intentionally forfeits an active match |
| Server -> both | `GAME_OVER` | Full snapshot plus `winner` and `reason`; client prints final scores and exits |

`winner` is `PLAYER_1`, `PLAYER_2`, or JSON `null` for a draw/no connected winner. Reasons are `VICTORY`, `ROUNDS_COMPLETE`, `USER_QUIT`, or `RECONNECT_TIMEOUT`.

## Stateful disconnect and reconnect handshake

1. EOF, socket reset/write failure, or heartbeat expiry detaches the failed socket. `ConnectionResetError` and `BrokenPipeError` are subclasses of `OSError`, which the worker/send paths handle explicitly.
2. The server retains the room, revealed letters, puzzle, scores, decrypted counts, round, and active turn. It records a monotonic deadline, default 60 seconds after detection, and broadcasts the paused snapshot.
3. The player reruns the client with the same alias and creates a **new TCP connection**. The initial `CONNECT` identifies the existing player.
4. Before accepting the return, the server checks expiry and rejects simultaneous use of the alias. It replaces the socket, clears that player's deadline, and sends `STATE_RESUME` to both players.
5. Once both players are connected, moves continue from the saved turn using the new state version. Identity checks prevent an old worker from detaching a replacement socket.

TCP FIN/EOF is normal when Ctrl+C closes this client without sending `DISCONNECT`; it is not mislabeled a reset. A real network outage may remain undetected until 30 seconds of peer silence. One-second socket timeouts allow polling and do not discard partial frames. If the grace expires, the connected opponent wins, or no connected player produces a null winner.

Recovery is process-memory state, not durable storage, and aliases are not authentication tokens. This design assumes a trusted lab.

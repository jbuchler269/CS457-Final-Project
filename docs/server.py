#!/usr/bin/env python3
"""Authoritative Cipher Clash server with in-memory reconnect recovery."""

import argparse
import logging
import re
import socket
import threading
import time
import uuid

from protocol import MessageReader, ProtocolError, positive_seconds, send_message, validate_port

LOG = logging.getLogger("cipher_clash")
ROLES = ("PLAYER_1", "PLAYER_2")
SUB_KEY = "QWERTYUIOPASDFGHJKLZXCVBNM"
NORM_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
PUZZLES = [
    ("COMPUTER NETWORKS", "Classic Caesar Cipher (Fixed Shift +3)"),
    ("SOCKET PROGRAMMING", "Atbash Cipher (Reverse Alphabet Substitution)"),
    ("CIPHER CLASH", "Monoalphabetic Substitution Cipher (QWERTY Key)"),
]


def encrypt_caesar(plaintext, shift=3):
  key = NORM_ALPHABET[shift % 26:] + NORM_ALPHABET[:shift % 26]
  return plaintext.translate(str.maketrans(NORM_ALPHABET, key))


def encrypt_atbash(plaintext):
  return plaintext.translate(str.maketrans(NORM_ALPHABET, NORM_ALPHABET[::-1]))


def encrypt_substitution(plaintext):
  return plaintext.translate(str.maketrans(NORM_ALPHABET, SUB_KEY))


def get_puzzle(round_index):
  plaintext, hint = PUZZLES[round_index % len(PUZZLES)]
  encrypt = (encrypt_caesar, encrypt_atbash, encrypt_substitution)[round_index % 3]
  return {"plaintext": plaintext, "ciphertext": encrypt(plaintext), "hint": hint}


def close_socket(conn):
  try:
    conn.shutdown(socket.SHUT_RDWR)
  except OSError:
    # Already-disconnected sockets need only release their local descriptor.
    pass
  conn.close()


class Player:
  def __init__(self, alias, conn):
    self.alias = alias
    self.conn = conn
    self.last_seen = time.monotonic()
    self.deadline = None
    self.session = None
    self.role = None


class CipherGameSession:
  def __init__(self, p1, p2, grace_period):
    self.session_id = uuid.uuid4().hex[:12]
    self.players = dict(zip(ROLES, (p1, p2)))
    self.grace_period = grace_period
    self.lock = threading.RLock()
    self.scores = dict.fromkeys(ROLES, 0)
    self.decrypted_count = dict.fromkeys(ROLES, 0)
    self.current_round = 0
    self.active_turn = ROLES[0]
    self.game_active = True
    self.version = 0
    self.load_next_puzzle()
    for role, player in self.players.items():
      player.session, player.role = self, role

  def load_next_puzzle(self):
    puzzle = get_puzzle(self.current_round)
    self.current_plaintext = puzzle["plaintext"]
    self.current_ciphertext = puzzle["ciphertext"]
    self.current_hint = puzzle["hint"]
    self.revealed_letters = {" "}

  def get_masked_display(self):
    return "".join(c if c in self.revealed_letters else "_" for c in self.current_plaintext)

  def snapshot(self, role, msg_type="STATE_UPDATE", message=""):
    paused = any(p.conn is None for p in self.players.values())
    return {
        "msg_type": msg_type, "session_id": self.session_id,
        "player_id": role, "alias": self.players[role].alias,
        "ciphertext": self.current_ciphertext, "hint": self.current_hint,
        "masked_text": self.get_masked_display(),
        "revealed_letters": sorted(self.revealed_letters),
        "scores": dict(self.scores), "decrypted_count": dict(self.decrypted_count),
        "active_turn": self.active_turn, "round": self.current_round + 1,
        "state_version": self.version, "paused": paused,
        "your_turn": self.game_active and not paused and role == self.active_turn,
        "player_status": {
            pid: "CONNECTED" if p.conn else "TEMPORARILY_DISCONNECTED"
            for pid, p in self.players.items()
        },
        "message": message,
    }

  def send(self, player, message):
    conn = player.conn
    if conn is None:
      return
    try:
      send_message(conn, message)
    except OSError as exc:
      self.disconnect(player, conn, f"{type(exc).__name__}: {exc}")

  def broadcast(self, msg_type="STATE_UPDATE", message=""):
    for role, player in self.players.items():
      self.send(player, self.snapshot(role, msg_type, message))

  def start(self):
    with self.lock:
      LOG.info("Session %s started: %s vs %s", self.session_id,
               self.players[ROLES[0]].alias, self.players[ROLES[1]].alias)
      for role, player in self.players.items():
        self.send(player, {"msg_type": "GAME_START", "player_id": role,
                           "alias": player.alias, "session_id": self.session_id,
                           "message": f"Connected as {role}."})
      self.broadcast(message="Match started! Round 1: Caesar Cipher.")

  def disconnect(self, player, conn, reason):
    with self.lock:
      if player.conn is not conn:
        return
      player.conn = None
      close_socket(conn)
      if not self.game_active:
        return
      player.deadline = time.monotonic() + self.grace_period
      self.version += 1
      LOG.warning(
          "Session %s %s (%s) TEMPORARILY_DISCONNECTED: %s; "
          "preserving state for %.1fs: masked=%r scores=%s turn=%s round=%s",
          self.session_id, player.alias, player.role, reason, self.grace_period,
          self.get_masked_display(), self.scores, self.active_turn, self.current_round + 1)
      self.broadcast(message=f"{player.alias} temporarily disconnected. "
                     f"State preserved; match paused for up to {self.grace_period:g}s.")

  def resume(self, player, conn):
    with self.lock:
      player.conn = conn
      player.deadline = None
      player.last_seen = time.monotonic()
      self.version += 1
      LOG.info("Session %s %s reattached; STATE_RESUME: masked=%r scores=%s turn=%s",
               self.session_id, player.alias, self.get_masked_display(),
               self.scores, self.active_turn)
      self.broadcast("STATE_RESUME", f"{player.alias} reconnected; authoritative state resumed.")

  def finish(self, winner, reason):
    self.game_active = False
    for role, player in self.players.items():
      message = self.snapshot(role, "GAME_OVER", f"Game over: {reason}")
      message.update(winner=winner, reason=reason)
      self.send(player, message)
      if player.conn is not None:
        close_socket(player.conn)
        player.conn = None
    LOG.info("Session %s GAME_OVER winner=%s reason=%s scores=%s",
             self.session_id, winner, reason, self.scores)

  def expire(self, now):
    with self.lock:
      expired = [role for role, p in self.players.items()
                 if p.deadline is not None and now >= p.deadline]
      if self.game_active and expired:
        connected = [role for role, p in self.players.items() if p.conn is not None]
        self.finish(connected[0] if len(connected) == 1 else None, "RECONNECT_TIMEOUT")

  def move(self, player, conn, message):
    with self.lock:
      if player.conn is not conn or not self.game_active:
        return
      error = None
      payload = message.get("payload")
      if any(p.conn is None for p in self.players.values()):
        error = "Match paused until both players reconnect."
      elif message.get("player_id") != player.role or player.role != self.active_turn:
        error = "Out of turn action or incorrect player identity."
      elif (type(message.get("state_version")) is not int
            or message["state_version"] != self.version):
        error = "Stale state; use the latest state_version."
      elif not isinstance(payload, dict) or not isinstance(payload.get("value"), str):
        error = "Expected an action and a string value."
      else:
        action, value = payload.get("action"), payload["value"].strip().upper()
        if action not in ("guess_letter", "guess_phrase"):
          error = "Unknown action type."
        elif action == "guess_letter" and (len(value) != 1 or value not in NORM_ALPHABET):
          error = "Guess one ASCII letter A-Z."
        elif action == "guess_letter" and value in self.revealed_letters:
          error = f"Letter '{value}' was already revealed."
        elif action == "guess_phrase" and not value:
          error = "Phrase must not be empty."
      if error:
        self.send(player, {"msg_type": "ERROR", "message": error})
        self.send(player, self.snapshot(player.role, message=error))
        return

      role = player.role
      round_won = False
      if action == "guess_letter" and value in self.current_plaintext:
        self.revealed_letters.add(value)
        self.scores[role] += 2
        text = f"Correct! Letter '{value}' found (+2 pts)."
        round_won = all(c in self.revealed_letters for c in self.current_plaintext)
        if round_won:
          self.scores[role] += 5
          text += " Full phrase solved by letters! +5 bonus pts."
      elif action == "guess_phrase" and value == self.current_plaintext:
        self.revealed_letters.update(self.current_plaintext)
        self.scores[role] += 10
        round_won = True
        text = f"Correct full decryption by {role}! +10 pts."
      else:
        text = f"Incorrect guess: '{value}'. Turn switches."
        self.active_turn = ROLES[1] if role == ROLES[0] else ROLES[0]
      self.version += 1
      if round_won:
        self.decrypted_count[role] += 1
      if self.scores[role] >= 15 or self.decrypted_count[role] >= 3:
        self.finish(role, "VICTORY")
      elif round_won and self.current_round == len(PUZZLES) - 1:
        winner = None if self.scores[ROLES[0]] == self.scores[ROLES[1]] else max(self.scores, key=self.scores.get)
        self.finish(winner, "ROUNDS_COMPLETE")
      else:
        if round_won:
          self.current_round += 1
          self.load_next_puzzle()
          text += f" Advancing to round {self.current_round + 1}!"
        self.broadcast(message=text)


class Server:
  def __init__(self, port, host="0.0.0.0", grace_period=60, heartbeat_timeout=30):
    self.port, self.host = port, host
    self.grace_period, self.heartbeat_timeout = grace_period, heartbeat_timeout
    self.lock = threading.RLock()
    self.players = {}
    self.sessions = set()
    self.waiting_player = None
    self.stop_event = threading.Event()
    self.ready = threading.Event()
    self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self.connections = set()
    self.workers = []

  def register(self, alias, conn):
    with self.lock:
      existing = self.players.get(alias)
      if existing:
        session = existing.session
        if session:
          with session.lock:
            session.expire(time.monotonic())
            if session.game_active:
              if existing.conn is not None:
                raise ProtocolError("Alias already connected; use a distinct alias or wait for drop detection.")
              session.resume(existing, conn)
              return existing
        elif existing.conn is not None:
          raise ProtocolError("Alias already waiting in the lobby.")
        self.players.pop(alias, None)

      player = Player(alias, conn)
      self.players[alias] = player
      if self.waiting_player is None:
        self.waiting_player = player
        send_message(conn, {"msg_type": "LOBBY_WAIT", "alias": alias,
                            "message": "Waiting for an opponent."})
      else:
        opponent = self.waiting_player
        self.waiting_player = None
        session = CipherGameSession(opponent, player, self.grace_period)
        self.sessions.add(session)
        session.start()
      return player

  def disconnected(self, player, conn, reason):
    if player.session:
      player.session.disconnect(player, conn, reason)
    else:
      with self.lock:
        # A lobby player can have been paired while this worker was exiting.
        if player.session:
          player.session.disconnect(player, conn, reason)
        elif player.conn is conn:
          player.conn = None
          if self.waiting_player is player:
            self.waiting_player = None
          if self.players.get(player.alias) is player:
            del self.players[player.alias]
          LOG.info("Lobby player %s disconnected: %s", player.alias, reason)
          close_socket(conn)

  def handle_client(self, conn):
    player = None
    reason = "EOF"
    try:
      conn.settimeout(1)
      reader = MessageReader(conn)
      deadline = time.monotonic() + 10
      while not self.stop_event.is_set():
        try:
          message = reader.receive()
          break
        except socket.timeout:
          if time.monotonic() >= deadline:
            raise ProtocolError("CONNECT handshake timed out")
      else:
        return
      if message is None:
        return
      alias = message.get("alias")
      if (message["msg_type"] != "CONNECT" or not isinstance(alias, str)
          or re.fullmatch(r"[A-Za-z0-9_-]{1,32}", alias) is None):
        raise ProtocolError("CONNECT requires alias: 1-32 letters, digits, underscores or hyphens.")
      player = self.register(alias, conn)
      while not self.stop_event.is_set():
        try:
          message = reader.receive()
        except socket.timeout:
          continue
        if message is None:
          break
        session = player.session
        if session is None:
          with self.lock:
            session = player.session
            if session is None:
              if player.conn is not conn:
                break
              player.last_seen = time.monotonic()
              if message["msg_type"] == "PING":
                send_message(conn, {"msg_type": "PONG"})
              elif message["msg_type"] == "DISCONNECT":
                break
              else:
                send_message(conn, {"msg_type": "ERROR", "message": "Waiting for an opponent."})
              continue
        with session.lock:
          if player.conn is not conn:
            break
          player.last_seen = time.monotonic()
          msg_type = message["msg_type"]
          if msg_type == "PING":
            session.send(player, {"msg_type": "PONG"})
          elif msg_type == "MOVE":
            session.move(player, conn, message)
          elif msg_type == "DISCONNECT":
            if session.game_active:
              session.finish(ROLES[1] if player.role == ROLES[0] else ROLES[0], "USER_QUIT")
            break
          else:
            send_message(conn, {"msg_type": "ERROR", "message": "Expected PING, MOVE in a match, or DISCONNECT."})
    except ProtocolError as exc:
      reason = f"ProtocolError: {exc}"
      LOG.warning("%s", reason)
      try:
        send_message(conn, {"msg_type": "ERROR", "message": str(exc)})
      except OSError as send_exc:
        LOG.warning("Cannot send protocol error: %s", send_exc)
    except OSError as exc:
      reason = f"{type(exc).__name__}: {exc}"
      if not self.stop_event.is_set() and (player is None or player.conn is conn):
        LOG.warning("Socket failure: %s", reason)
    finally:
      if player:
        self.disconnected(player, conn, reason)
      close_socket(conn)
      with self.lock:
        self.connections.discard(conn)

  def maintain(self):
    while not self.stop_event.wait(0.25):
      with self.lock:
        now = time.monotonic()
        for player in list(self.players.values()):
          session = player.session
          with session.lock if session else self.lock:
            if player.conn and now - player.last_seen >= self.heartbeat_timeout:
              self.disconnected(player, player.conn, "HEARTBEAT_TIMEOUT")
        for session in list(self.sessions):
          session.expire(now)
          if not session.game_active:
            self.sessions.remove(session)
            for player in session.players.values():
              if self.players.get(player.alias) is player:
                del self.players[player.alias]
        self.workers = [worker for worker in self.workers if worker.is_alive()]

  def start(self):
    try:
      self.server_socket.bind((self.host, self.port))
      self.port = self.server_socket.getsockname()[1]
      self.server_socket.listen(32)
      self.server_socket.settimeout(0.25)
      LOG.info("Cipher Clash listening on %s:%s; reconnect grace=%ss",
               self.host, self.port, self.grace_period)
      maintenance = threading.Thread(target=self.maintain, daemon=True)
      maintenance.start()
      self.ready.set()
      while not self.stop_event.is_set():
        try:
          conn, addr = self.server_socket.accept()
        except socket.timeout:
          continue
        LOG.info("Connection accepted from %s", addr)
        worker = threading.Thread(target=self.handle_client, args=(conn,), daemon=True)
        with self.lock:
          self.connections.add(conn)
          self.workers.append(worker)
        worker.start()
    except KeyboardInterrupt:
      LOG.info("Server shutting down.")
    except OSError:
      if not self.stop_event.is_set():
        raise
    finally:
      self.stop()
      for worker in self.workers:
        worker.join(timeout=2)

  def stop(self):
    self.stop_event.set()
    self.server_socket.close()
    with self.lock:
      for session in self.sessions:
        with session.lock:
          session.game_active = False
      for conn in list(self.connections):
        close_socket(conn)


def main():
  parser = argparse.ArgumentParser(description="Cipher Clash server")
  parser.add_argument("-p", "--port", required=True, type=validate_port)
  parser.add_argument("--host", default="0.0.0.0")
  parser.add_argument("--grace-period", type=positive_seconds, default=60)
  parser.add_argument("--heartbeat-timeout", type=positive_seconds, default=30)
  args = parser.parse_args()
  logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
  try:
    Server(args.port, args.host, args.grace_period, args.heartbeat_timeout).start()
  except OSError as exc:
    LOG.error("Server failed: %s", exc)
    raise SystemExit(1) from exc


if __name__ == "__main__":
  main()

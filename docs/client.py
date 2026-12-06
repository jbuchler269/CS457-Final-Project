#!/usr/bin/env python3
"""Interactive Cipher Clash client; rerun with the same alias to resume."""

import argparse
import re
import socket
import threading
import time

from protocol import MessageReader, ProtocolError, send_message, validate_port


def render_game_screen(state):
  print("\n" + "=" * 60)
  print(f"CIPHER CLASH - ROUND {state['round']} | {state['alias']} ({state['player_id']})")
  print(f"Hint / Cipher Type   : {state['hint']}")
  print(f"Encrypted Ciphertext : {state['ciphertext']}")
  print(f"Masked Progress      : {state['masked_text']}")
  print(f"Scores: {state['scores']} | Active turn: {state['active_turn']}")
  print(f"[{state['msg_type']}] {state['message']}")
  if state["paused"]:
    print("[PAUSED] Opponent disconnected. State is preserved; waiting for reconnection.")
  elif state["your_turn"]:
    print("YOUR TURN: l <letter> or p <full phrase> (q forfeits).")
  else:
    print("[WAIT] Waiting for opponent's turn.")
  print("=" * 60, flush=True)


def run_client(sock, alias):
  lock = threading.Lock()
  state = {}
  stopped = threading.Event()
  send_message(sock, {"msg_type": "CONNECT", "alias": alias, "client_version": "2.0"})

  def console():
    while not stopped.is_set():
      try:
        command = input().strip()
      except EOFError:
        print("[INFO] Console closed. Rerun with the same alias to reconnect.", flush=True)
        stopped.set()
        return
      action, _, value = command.partition(" ")
      with lock:
        if stopped.is_set():
          return
        if action == "q":
          message = {"msg_type": "DISCONNECT"}
        elif action in ("l", "p") and value and state.get("your_turn"):
          message = {
              "msg_type": "MOVE", "player_id": state["player_id"],
              "state_version": state["state_version"],
              "payload": {"action": "guess_letter" if action == "l" else "guess_phrase",
                          "value": value},
          }
        else:
          print("[ERROR] Use l <letter> or p <phrase> on your turn; q forfeits.", flush=True)
          continue
        try:
          send_message(sock, message)
        except OSError as exc:
          print(f"[ERROR] {type(exc).__name__}: {exc}. Reconnect with alias {alias}.", flush=True)
          stopped.set()
          return
        state["your_turn"] = False

  threading.Thread(target=console, daemon=True).start()
  reader = MessageReader(sock)
  last_ping = time.monotonic()
  last_received = time.monotonic()
  try:
    while not stopped.is_set():
      if time.monotonic() - last_ping >= 5:
        with lock:
          send_message(sock, {"msg_type": "PING"})
        last_ping = time.monotonic()
      try:
        message = reader.receive()
      except socket.timeout:
        if time.monotonic() - last_received >= 30:
          raise TimeoutError("No server traffic for 30 seconds")
        continue
      if message is None:
        print(f"[INFO] Server connection closed. Rerun with alias {alias} to resume within the grace period.")
        return 0
      last_received = time.monotonic()
      msg_type = message["msg_type"]
      if msg_type in ("STATE_UPDATE", "STATE_RESUME"):
        with lock:
          state.clear()
          state.update(message)
          render_game_screen(message)
      elif msg_type == "GAME_OVER":
        print(f"[GAME_OVER] Winner: {message['winner']} | Scores: {message['scores']} | {message['reason']}")
        return 0
      elif msg_type != "PONG":
        print(f"[{msg_type}] {message.get('message', '')}", flush=True)
        if msg_type == "ERROR" and not state:
          return 1
  finally:
    stopped.set()
  return 0


def main():
  parser = argparse.ArgumentParser(description="Cipher Clash client")
  parser.add_argument("-i", "--hostname", required=True)
  parser.add_argument("-p", "--port", required=True, type=validate_port)
  parser.add_argument("-a", "--alias", help="Stable player alias used again when reconnecting")
  args = parser.parse_args()
  try:
    alias = args.alias or input("Player alias (reuse when reconnecting): ").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", alias) is None:
      parser.error("Alias must contain 1-32 letters, digits, underscores or hyphens")
    print(f"[INFO] Resolving '{args.hostname}'...", flush=True)
    server_ip = socket.gethostbyname(args.hostname)
    print(f"[INFO] Resolved to {server_ip}; connecting as {alias}...", flush=True)
    with socket.create_connection((server_ip, args.port), timeout=10) as sock:
      sock.settimeout(1)
      return run_client(sock, alias)
  except socket.gaierror as exc:
    print(f"[ERROR] DNS resolution failed: {exc}. Check R1 DNS and server.buchler.edu.")
    return 1
  except (OSError, ProtocolError) as exc:
    print(f"[ERROR] {type(exc).__name__}: {exc}. Rerun with the same alias to resume.")
    return 1
  except (KeyboardInterrupt, EOFError):
    print("\n[INFO] Client stopped. State is preserved; rerun with the same alias to reconnect.")
    return 0


if __name__ == "__main__":
  raise SystemExit(main())

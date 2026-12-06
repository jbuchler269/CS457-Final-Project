"""Bounded newline-delimited JSON framing for a TCP byte stream."""

import argparse
import json

MAX_MESSAGE_BYTES = 65536


class ProtocolError(ValueError):
  pass


class MessageReader:
  def __init__(self, sock):
    self.sock = sock
    self.buffer = bytearray()

  def receive(self):
    while b"\n" not in self.buffer:
      chunk = self.sock.recv(4096)
      if not chunk:
        if self.buffer:
          raise ProtocolError("EOF in an incomplete JSON frame")
        return None
      self.buffer.extend(chunk)
      if b"\n" not in self.buffer and len(self.buffer) > MAX_MESSAGE_BYTES:
        raise ProtocolError("JSON frame exceeds 64 KiB")
    line, _, remaining = self.buffer.partition(b"\n")
    self.buffer = bytearray(remaining)
    if len(line) > MAX_MESSAGE_BYTES:
      raise ProtocolError("JSON frame exceeds 64 KiB")
    try:
      message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
      raise ProtocolError(f"Invalid UTF-8 JSON: {exc}") from exc
    if not isinstance(message, dict) or not isinstance(message.get("msg_type"), str):
      raise ProtocolError("Expected a JSON object with a string msg_type")
    return message


def send_message(sock, message):
  data = json.dumps(message, ensure_ascii=True, allow_nan=False).encode("utf-8")
  if len(data) > MAX_MESSAGE_BYTES:
    raise ProtocolError("JSON frame exceeds 64 KiB")
  sock.sendall(data + b"\n")


def validate_port(value):
  try:
    port = int(value)
  except ValueError as exc:
    raise argparse.ArgumentTypeError(f"Invalid port: {value}") from exc
  if not 1024 <= port <= 65535:
    raise argparse.ArgumentTypeError("Port must be between 1024 and 65535")
  return port


def positive_seconds(value):
  try:
    seconds = float(value)
  except ValueError as exc:
    raise argparse.ArgumentTypeError("Expected a positive number of seconds") from exc
  if not 0 < seconds < float("inf"):
    raise argparse.ArgumentTypeError("Expected a finite positive number of seconds")
  return seconds

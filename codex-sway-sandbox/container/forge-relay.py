#!/usr/bin/env python3
"""Expose the per-instance Forge Unix broker on sandbox-local loopback."""

from __future__ import annotations

import argparse
import select
import socket
import threading


def relay(left: socket.socket, right: socket.socket) -> None:
    peers = {left: right, right: left}
    readable = [left, right]
    while readable:
        ready, _write, _error = select.select(readable, [], readable, 30)
        if not ready:
            return
        for source in ready:
            try:
                chunk = source.recv(65536)
            except OSError:
                return
            if not chunk:
                readable.remove(source)
                try:
                    peers[source].shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                continue
            try:
                peers[source].sendall(chunk)
            except OSError:
                return


def handle(client: socket.socket, broker_path: str) -> None:
    with client:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(broker_path)
        except OSError:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            upstream.close()
            return
        with upstream:
            relay(client, upstream)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", type=int, default=31337)
    parser.add_argument("--socket", default="/run/host-control/forge-broker.sock")
    args = parser.parse_args()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", args.listen))
    listener.listen(16)
    while True:
        client, _address = listener.accept()
        threading.Thread(target=handle, args=(client, args.socket), daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())

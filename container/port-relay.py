#!/usr/bin/env python3
"""Agent Box port relay.

Usage: port-relay.py LISTEN:TARGET [LISTEN:TARGET ...]

Listens on 0.0.0.0 for each pair and forwards every accepted connection to
127.0.0.1:TARGET. Runs inside the podman sandbox, pre-launched by the
launcher, to bridge a loopback-bound server (codex's login callback) to a
port podman's published ports can reach (the container's interface).
"""

import socket
import sys
import threading

BUF = 65536
CONNECT_TIMEOUT = 5
RESPONSE_TIMEOUT = 30


def pump(src, dst):
    try:
        while True:
            data = src.recv(BUF)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def handle(conn, target):
    try:
        up = socket.create_connection(("127.0.0.1", target), timeout=CONNECT_TIMEOUT)
    except OSError:
        conn.close()
        return
    done = threading.Event()

    def pump_up():
        pump(up, conn)
        done.set()

    # Both directions on threads; when the upstream finishes (codex sends Connection: close),
    # closing both sockets forces the client->upstream pump's recv to fail and the handler
    # returns, instead of parking on a keep-alive connection forever.
    threading.Thread(target=pump_up, daemon=True).start()
    threading.Thread(target=pump, args=(conn, up), daemon=True).start()
    done.wait(RESPONSE_TIMEOUT)
    conn.close()
    up.close()


def serve(listen, target):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", listen))
    s.listen(16)
    while True:
        conn, _ = s.accept()
        threading.Thread(target=handle, args=(conn, target), daemon=True).start()


def main(argv):
    pairs = []
    for arg in argv[1:]:
        listen, sep, target = arg.partition(":")
        if not sep:
            print(f"port-relay: bad pair {arg!r} (want LISTEN:TARGET)", file=sys.stderr)
            return 2
        try:
            listen, target = int(listen), int(target)
        except ValueError:
            print(f"port-relay: bad pair {arg!r} (want LISTEN:TARGET)", file=sys.stderr)
            return 2
        if not (1 <= listen <= 65535) or not (1 <= target <= 65535):
            print(f"port-relay: port out of range in {arg!r}", file=sys.stderr)
            return 2
        pairs.append((listen, target))
    if not pairs:
        print("usage: port-relay.py LISTEN:TARGET [LISTEN:TARGET ...]", file=sys.stderr)
        return 2
    for listen, target in pairs[1:]:
        threading.Thread(target=serve, args=(listen, target), daemon=True).start()
    serve(*pairs[0])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

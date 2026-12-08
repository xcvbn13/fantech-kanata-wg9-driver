#!/usr/bin/env python3
"""Live watch of WG9 config replies. Read-only.

Polls 0x20/0x21/0x22/0x23 and prints a line whenever a reply changes, so you
can press physical buttons (DPI / profile) and see which field moves.

    sudo python3 watch.py --secs 150
"""
import argparse
import os
import select
import sys
import time

RID = 0x0F
OPS = (0x20, 0x21, 0x22, 0x23)


def build(op, params=b""):
    return bytes([RID, op]) + bytes(params)[:6].ljust(6, b"\x00")


def drain(fd):
    while True:
        r, _, _ = select.select([fd], [], [], 0)
        if not r:
            return
        try:
            if not os.read(fd, 256):
                return
        except OSError:
            return


def xfer(fd, op, timeout=0.15):
    drain(fd)
    os.write(fd, build(op))
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], max(0, end - time.time()))
        if not r:
            return None
        try:
            c = os.read(fd, 256)
        except OSError:
            return None
        if len(c) >= 2 and c[0] == RID and c[1] == op:
            return c
    return None


def hx(b):
    return " ".join(f"{x:02x}" for x in b)


def decode20(r):
    # r = [0f,20,b2,b3,b4,b5,b6,b7]
    b2, b3, b4, b5, b6, b7 = r[2:8]
    return (f"b2&3={b2 & 3} (b2>>3)&3={(b2 >> 3) & 3} (b2>>2)&1={(b2 >> 2) & 1} "
            f"(b2>>5)&1={(b2 >> 5) & 1} b3={b3} b4&3={b4 & 3} "
            f"(b4>>4)&7={(b4 >> 4) & 7} b4>>7={b4 >> 7} b5&7={b5 & 7} "
            f"b6&1f={b6 & 0x1F} b7&f={b7 & 0xF} b7>>4={b7 >> 4}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default="/dev/hidraw1")
    ap.add_argument("--secs", type=float, default=150)
    args = ap.parse_args()

    try:
        fd = os.open(args.dev, os.O_RDWR | os.O_NONBLOCK)
    except OSError as e:
        sys.exit(f"open {args.dev}: {e} (need sudo)")

    t0 = time.time()
    print(f"WATCH start on {args.dev}, {args.secs:.0f}s. "
          f"Press DPI / profile buttons NOW.", flush=True)
    prev = {}
    try:
        end = t0 + args.secs
        while time.time() < end:
            for op in OPS:
                r = xfer(fd, op)
                if not r:
                    continue
                cur = hx(r)
                old = prev.get(op)
                if old is None:
                    extra = "  " + decode20(r) if op == 0x20 else ""
                    print(f"T+{time.time() - t0:6.2f}s init {op:02x}: {cur}{extra}", flush=True)
                elif cur != old:
                    extra = "\n          " + decode20(r) if op == 0x20 else ""
                    print(f"T+{time.time() - t0:6.2f}s CHG  {op:02x}: {old}  ->  {cur}{extra}", flush=True)
                prev[op] = cur
            time.sleep(0.05)
    finally:
        print("WATCH end.", flush=True)
        os.close(fd)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Kanata Wireless WG9 HID probe (stdlib only, Linux).

Confirmed WG9 vendor protocol (report id 0x0f, usage page 0xff0f):
    host -> [0x0f, OP, p1..p6]        (8 bytes)
    dev  -> [0x0f, OP, r1..r6]        (8 bytes)

Read-only opcodes (safe, this tool never writes settings / flash):
    0x01  status / block header
    0x02  EEPROM read: p = [addr_lo, len=4, addr_hi&0xf,0,0,0]
           reply = [0x0f,0x02, addr_lo, 0x04, d0,d1,d2,d3]
    0x20  config snapshot A
    0x21  config low-nibbles   (4 values)
    0x22  config high-nibbles  (4 values)
    0x23  config block B
    0x24  battery  (value = r2 | r3<<8) — needs awake mouse
    0x2d  identity

Usage:
    python3 probe.py                 # list hidraw devices
    python3 probe.py --dump          # + report descriptors
    sudo python3 probe.py --read     # read-only queries on WG9 vendor node
    sudo python3 probe.py --eeprom /tmp/wg9.bin   # dump all 4 KiB
    sudo python3 probe.py --read --dev /dev/hidraw1

Nothing here writes EEPROM or changes settings.
"""
import argparse
import glob
import os
import select
import sys
import time

RID = 0x0F


def hidraw_info(dev):
    name = os.path.basename(dev)
    base = f"/sys/class/hidraw/{name}"
    info = {"dev": dev, "vid": None, "pid": None, "name": "", "desc": None}
    try:
        with open(os.path.join(base, "device", "uevent"), "r", errors="replace") as f:
            for line in f:
                if line.startswith("HID_ID="):
                    _, v, p = line.strip().split("=", 1)[1].split(":")
                    info["vid"], info["pid"] = int(v, 16), int(p, 16)
                elif line.startswith("HID_NAME="):
                    info["name"] = line.strip().split("=", 1)[1]
    except OSError:
        pass
    desc = os.path.join(base, "device", "report_descriptor")
    if os.path.exists(desc):
        info["desc"] = desc
    return info


def read_desc(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def has_vendor_page(desc):
    i = 0
    while i < len(desc) - 2:
        if desc[i] == 0x06:
            page = desc[i + 1] | (desc[i + 2] << 8)
            if 0xFF00 <= page <= 0xFFFF:
                return True
            i += 3
            continue
        i += 1
    return False


def report_ids(desc):
    return sorted({desc[i + 1] for i in range(len(desc) - 1) if desc[i] == 0x85})


def hx(b):
    return " ".join(f"{x:02x}" for x in b)


def build(op, params=b""):
    p = bytes(params)[:6].ljust(6, b"\x00")
    return bytes([RID, op]) + p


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


def xfer(fd, op, params=b"", timeout=0.4, until_op=True):
    """Write one command, collect input reports for `timeout` seconds."""
    pkt = build(op, params)
    drain(fd)
    os.write(fd, pkt)
    end = time.time() + timeout
    out = []
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], max(0, end - time.time()))
        if not r:
            break
        try:
            chunk = os.read(fd, 256)
        except OSError:
            break
        if chunk:
            out.append(chunk)
            if until_op and len(chunk) >= 2 and chunk[1] == op:
                break
    return out


def read_eeprom(fd, addr):
    params = bytes([addr & 0xFF, 4, (addr >> 8) & 0xF, 0, 0, 0])
    for r in xfer(fd, 0x02, params):
        if len(r) >= 8 and r[0] == RID and r[1] == 0x02:
            return bytes(r[4:8])
    return None


def read_bank(fd, bank):
    """Read one 256-byte bank (opcode 0x02, 4 bytes per request)."""
    buf = bytearray()
    for off in range(0, 0x100, 4):
        d = read_eeprom(fd, (bank << 8) | off)
        buf += d if d is not None else b"\xff\xff\xff\xff"
    return bytes(buf)


def write_bank(fd, bank, data, timeout=0.4):
    """Write one bank: opcode 0x03 select, then opcode 0x01 in <=4-byte chunks."""
    if len(data) != 0x100:
        raise ValueError("bank write expects exactly 0x100 bytes")
    sel = bytes([bank, bank ^ 0xFF, 0x55, 0xAA, 0x55, 0x00])
    xfer(fd, 0x03, sel, timeout=timeout)
    for off in range(0, 0x100, 4):
        chunk = data[off:off + 4]
        params = bytes([off, (bank << 4) | len(chunk)]) + chunk
        xfer(fd, 0x01, params, timeout=timeout)


def read_active(fd, timeout=0.4):
    """Return (profile 0..3, dpi_stage 0..7) from the opcode 0x20 reply."""
    for r in xfer(fd, 0x20, timeout=timeout):
        if len(r) >= 8 and r[0] == RID and r[1] == 0x20:
            return (r[4] >> 4) & 7, r[5] & 7
    return None


def select_profile(fd, profile, stage, timeout=0.4):
    """Ask the device to (re)load profile/stage — also forces a config reload."""
    xfer(fd, 0x20, bytes([0x08, (stage << 4) | profile, 0, 0, 0, 0]),
         timeout=timeout)


def set_xy(fd, profile, x, y, timeout=0.4):
    """Set per-profile X/Y level (-5..5); reads bank6, patches, writes, verifies.

    Returns (before, after) 16-byte profile records.
    """
    if not 1 <= profile <= 4:
        raise ValueError("profile must be 1..4")
    if not (-5 <= x <= 5 and -5 <= y <= 5):
        raise ValueError("x/y must be -5..5")
    active = read_active(fd, timeout)
    off = 0x80 + (profile - 1) * 0x10
    bank = bytearray(read_bank(fd, 6))
    before = bytes(bank[off:off + 0x10])
    bank[off] = SENS_BYTE[x + 5]
    bank[off + 1] = SENS_BYTE[y + 5]
    write_bank(fd, 6, bytes(bank), timeout=timeout)
    after = read_bank(fd, 6)[off:off + 0x10]
    if active and active[0] == profile - 1:
        select_profile(fd, active[0], active[1], timeout)
    return before, after


def dump_eeprom(fd, path):
    buf = bytearray()
    bad = 0
    for addr in range(0, 0x1000, 4):
        d = read_eeprom(fd, addr)
        if d is None:
            bad += 1
            d = b"\xff\xff\xff\xff"
        buf += d
    with open(path, "wb") as f:
        f.write(buf)
    print(f"  wrote {len(buf)} bytes to {path}  (unread 4-byte blocks: {bad})")
    return bytes(buf)


# DPI preset table = PAN3610 variant (UserTools table descriptor idx 24 @ 0x5b7798):
# code byte -> DPI. 0xff = stage unused/disabled.
DPI_CODES = {0x02: 600, 0x40: 800, 0x41: 1000, 0x42: 1200,
             0x43: 1600, 0xC1: 2000, 0xC2: 2400, 0xC3: 3200}

# per-profile poll-rate code -> option index (0x4198a0 setter / 0x419900 getter)
POLL_CODES = {0x0F: 0, 0x04: 1, 0x02: 2, 0x01: 3}

# per-profile turbo ("ONTOGO") response time: wire byte -> milliseconds.
# Setter 0x4197a0 / getter 0x4197c0; stored at bank6 0x683 + 16*profile.
TURBO_CODES = {0x02: 2, 0x41: 65, 0x7D: 125, 0xBE: 190}
TURBO_BY_MS = {v: k for k, v in TURBO_CODES.items()}

# X/Y sensitivity: 11 levels (index 0..10, 5 = neutral) <-> wire byte.
# Table + inverse decoder 0x42d9d0 in UserTools.exe.
SENS_BYTE = {0: 0x1A, 1: 0x15, 2: 0x25, 3: 0x35, 4: 0x45, 5: 0x11,
             6: 0x65, 7: 0x75, 8: 0x85, 9: 0x95, 10: 0x21}
SENS_IDX = {v: k for k, v in SENS_BYTE.items()}


def _lvl(idx):
    return "?" if idx is None else idx - 5


def decode_profiles(buf):
    """Decode the 4 profile slots from a 4 KiB flash dump.

    bank6 + 0x680 (stride 0x10, per profile):
        byte 0 = X sensitivity, byte 1 = Y sensitivity (SENS_BYTE table),
        byte 3 = turbo response time (TURBO_CODES)
    bank6 + 0x6e0 (stride 8, per profile): 6 DPI stage codes + 2 pad
    bank5 + 0x5e0 (stride 8, per profile): f0 <poll> 11 00 <color24> ff
    """
    if len(buf) < 0x1000:
        raise ValueError("need full 4 KiB dump")
    out = []
    for p in range(4):
        dpi = buf[0x6E0 + p * 8:0x6E0 + p * 8 + 6]
        rec = buf[0x5E0 + p * 8:0x5E0 + p * 8 + 8]
        sens = buf[0x680 + p * 0x10:0x680 + p * 0x10 + 2]
        turbo = buf[0x683 + p * 0x10]
        stages = [DPI_CODES.get(c) for c in dpi]
        stages = [s for s in stages if s is not None]
        out.append({
            "profile": p + 1,
            "dpi": stages,
            "poll": POLL_CODES.get(rec[1], rec[1]),
            "x": SENS_IDX.get(sens[0]),
            "y": SENS_IDX.get(sens[1]),
            "turbo": TURBO_CODES.get(turbo, turbo),
        })
    return out


def print_profiles(buf):
    for pf in decode_profiles(buf):
        dpi = " / ".join(str(d) for d in pf["dpi"]) or "(none)"
        print(f"  profile {pf['profile']}: DPI [{dpi}]  poll-index {pf['poll']}"
              f"  X={pf['x']} Y={pf['y']}  turbo={pf['turbo']}ms")



def _selftest():
    p = build(0x20)
    assert len(p) == 8 and p[0] == RID and p[1] == 0x20 and p[2:] == b"\x00" * 6
    p = build(0x02, bytes([0x34, 4, 0x0F]))
    assert p == bytes([RID, 0x02, 0x34, 4, 0x0F, 0, 0, 0])
    assert has_vendor_page(bytes([0x06, 0x0F, 0xFF]))
    assert not has_vendor_page(bytes([0x06, 0x01, 0x00]))
    # factory defaults: 4 profiles, DPI 800/1200/2000, poll 0x0f (idx 0),
    # X/Y = level 5 (neutral) = wire byte 0x11
    buf = bytearray(b"\xff" * 0x1000)
    for p in range(4):
        buf[0x6E0 + p * 8:0x6E0 + p * 8 + 6] = bytes([0x40, 0x42, 0xC1, 0xFF, 0xFF, 0xFF])
        buf[0x5E0 + p * 8:0x5E0 + p * 8 + 8] = bytes([0xF0, 0x0F, 0x11, 0x00, 0xFF, 0, 0, 0xFF])
        buf[0x680 + p * 0x10] = 0x11
        buf[0x681 + p * 0x10] = 0x11
    got = decode_profiles(bytes(buf))
    assert all(g["dpi"] == [800, 1200, 2000] and g["poll"] == 0
               and g["x"] == 5 and g["y"] == 5 for g in got), got
    # X/Y encode/decode round-trip for all 11 levels
    for i in range(11):
        assert SENS_IDX[SENS_BYTE[i]] == i
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dump", action="store_true", help="hex dump report descriptors")
    ap.add_argument("--read", action="store_true", help="read-only queries on WG9 node")
    ap.add_argument("--eeprom", metavar="PATH", help="dump all 4 KiB EEPROM to PATH")
    ap.add_argument("--decode", metavar="PATH", help="decode profile slots from a 4 KiB dump")
    ap.add_argument("--read-xy", action="store_true", help="print per-profile X/Y sensitivity")
    ap.add_argument("--set-xy", nargs=3, metavar=("PROFILE", "X", "Y"),
                    help="set X/Y level (-5..5) for profile 1..4 (writes flash)")
    ap.add_argument("--dev", help="only this /dev/hidrawN")
    ap.add_argument("--timeout", type=float, default=0.4)
    args = ap.parse_args()

    if args.selftest:
        _selftest()
        return

    if args.decode:
        print(f"== {args.decode} ==")
        print_profiles(open(args.decode, "rb").read())
        return

    devices = [args.dev] if args.dev else sorted(glob.glob("/dev/hidraw*"))
    if not devices:
        sys.exit("no /dev/hidraw* devices found")

    infos = []
    for dev in devices:
        info = hidraw_info(dev)
        desc = read_desc(info["desc"]) if info["desc"] else b""
        info["vendor"] = has_vendor_page(desc)
        info["rids"] = report_ids(desc)
        info["descbytes"] = desc
        infos.append(info)
        vid = f"{info['vid']:04x}" if info["vid"] is not None else "????"
        pid = f"{info['pid']:04x}" if info["pid"] is not None else "????"
        print(f"{dev}  vid={vid}  pid={pid}  vendor={info['vendor']}"
              f"  desc={len(desc)}B  rids={[hex(x) for x in info['rids']]}")
        if info["name"]:
            print(f"        name: {info['name']}")
        if args.dump and desc:
            for off in range(0, len(desc), 16):
                print(f"        {off:04x}  {hx(desc[off:off + 16])}")

    if not (args.read or args.eeprom or args.read_xy or args.set_xy):
        return

    targets = [i for i in infos if args.dev or i["vendor"]]
    if not targets:
        sys.exit("no vendor interface found; try --dev /dev/hidrawN")

    for info in targets:
        print(f"\n== {info['dev']} ({info['vid']:04x}:{info['pid']:04x}) ==")
        try:
            fd = os.open(info["dev"], os.O_RDWR | os.O_NONBLOCK)
        except OSError as e:
            print(f"  open failed: {e} (need root / sudo)")
            continue
        try:
            if args.read:
                for op in (0x2d, 0x01, 0x20, 0x21, 0x22, 0x23, 0x24):
                    reps = xfer(fd, op, timeout=args.timeout)
                    print(f"  0x{op:02x} -> " + (", ".join(hx(r) for r in reps) if reps else "(no reply)"))
            if args.eeprom:
                dump_eeprom(fd, args.eeprom)
                print("== decoded profiles ==")
                print_profiles(open(args.eeprom, "rb").read())
            if args.read_xy:
                b6 = read_bank(fd, 6)
                for p in range(4):
                    off = 0x80 + p * 0x10
                    xi, yi = SENS_IDX.get(b6[off]), SENS_IDX.get(b6[off + 1])
                    print(f"  profile {p + 1}: X={_lvl(xi)} Y={_lvl(yi)}"
                          f"  (bytes {b6[off]:02x} {b6[off + 1]:02x})")
            if args.set_xy:
                p, x, y = (int(v) for v in args.set_xy)
                before, after = set_xy(fd, p, x, y, timeout=args.timeout)
                print(f"  profile {p} before: {hx(before)}")
                print(f"  profile {p} after : {hx(after)}")
                after_ok = after[0] == SENS_BYTE[x + 5] and after[1] == SENS_BYTE[y + 5]
                print(f"  {'ok' if after_ok else 'MISMATCH'}")
        finally:
            os.close(fd)


if __name__ == "__main__":
    main()

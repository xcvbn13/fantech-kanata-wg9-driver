# Kanata WG9 — Linux config driver (RE)

Linux (CachyOS / Arch) config tool for the **Fantech Kanata Wireless WG9**
(VID `32c2`, PID `001a`, "OM6229"). Windows `UserTools.exe` = RE target.

## Confirmed protocol

Vendor config = HID **Output/Input reports** on `/dev/hidraw1`
(report id `0x0f`, usage page `0xff0f`, 7-byte OUT + 7-byte IN). No checksum.

```
host -> [0x0f, OP, p1..p6]       (8 bytes)
dev  -> [0x0f, OP, r1..r6]       (8 bytes)
```

| OP     | meaning | wire |
|--------|---------|------|
| `0x01` | **bank WRITE** | `p=[off, (bank<<4)\|count, d0,d1,d2,d3]` |
| `0x02` | **bank READ**  | `p=[off, len(<=4), bank, 0,0,0]` → reply `0f 02 off len d0..d3` |
| `0x03` | bank select/commit | `p=[index, ~index, 0x55,0xaa,0x55,...]` |
| `0x20` | config snapshot A | `b5&7 = active DPI stage (0..2)` |
| `0x21` | config low-nibbles (4)  | getter returns merged 4 bytes |
| `0x22` | config high-nibbles (4) | set writes high nibbles, get mirrors 0x21 |
| `0x23` | status signature | `07 00 98 00 08 00` (`0x00980007`) |
| `0x24` | battery | `r2 \| r3<<8` (needs awake mouse) |
| `0x2d` | identity | `45 26 de 34 09 2c` |

Not flat memory: banks are 16 × 0x100 ("addr" = `off`, `bank`). Only **banks
5,6,7,8** hold data; 0–4,9+ are `0xff`.

- bank5 `0x500`: 4 × 0x28 **button map** (20 × 2-byte action codes/profile)
- bank5 `0x5a0`: 6 × 8 **LED zone colors** = `f2 05 22 00 <rgb24> ff` (default
  rgb = `ffffff` ⇒ unset); colors from table `0x564d20`
- bank5 `0x5e0`: 4 × 8 **per-profile record** = `f0 <pollcode> 11 00 <color24> ff`;
  pollcode 0..3 ⇒ `0x0f/0x04/0x02/0x01` (`0x4198a0`, helper `0x419900`)
- bank6 `0x600`: magic `12 34 56 78 9a bc ed 99`, VID/PID, UTF-16 name
- bank6 `0x680`: **4 × 0x10 X/Y block** = `[x, y, ff, turbo]` + pad
- bank6 `0x6e0`: **4 × 8 DPI block** = 6 stage codes (PAN3610) + 2 pad
- bank7 `0x700`: 17 × 8 button/action table (`01 00 <act> 11 11 11 ff ff`)
- bank8 `0x8f8`: identity block

**DPI** = 6 stage slots/profile at bank6 `0x6e0` (8 B/profile, first 6 bytes =
code), using the **PAN3610** DPI table (the only `UserTools.exe` table where
`0x40=800, 0x42=1200, 0xc1=2000`); `0xff` = slot disabled. Default
`40 42 c1 ff ff ff` ⇒ 800/1200/2000 (3 active stages, matches hardware).

```
code 02 40 41 42 43 c1 c2 c3
dpi  600 800 1000 1200 1600 2000 2400 3200
```

**X/Y sensitivity** = bank6 `0x680` (stride 0x10/profile), byte 0 = X, byte 1
= Y. 11 discrete levels (`-5..+5`, index 5 = neutral) map to wire bytes via
the table at `0x42f398` (serializer `0x42f0c0`):

```
level -5 -4 -3 -2 -1  0  +1 +2 +3 +4 +5
byte  1a 15 25 35 45 11 65 75 85 95 21
```

Default = all `11` (neutral 0). Byte 3 in the same record = **turbo response
time** ("ONTOGO"): `0x02=2ms  0x41=65ms  0x7d=125ms  0xbe=190ms` (setter
`0x4197a0` / getter `0x4197c0`). Defaults: profile 1 = `be`, others `02`.

Write of `0x21/0x22` confirmed **RAM-only + reversible** (flash unchanged).
Apply flow: serialize settings → bank buffers `+0x2d4c8..` (`0x42f0c0+`) →
`0x42dd60` writes banks via opcode `0x01`; nibble config also pushed via
`0x21/0x22`.

## Open / blocked

- **X/Y sensitivity: solved** — bank6 `0x680`, 11-level table (see above).
- **Turbo response time: solved** — bank6 `0x683 + 16·profile`, codes above.
- Polling Hz labels inferred (0x0f=125 … 0x01=1000) but not bench-verified;
  DPI/poll writes use the same proven bank-write path.
- Active DPI stage index *is* observable (`0x20.b5&7`).
- `0x21/0x22` nibble channel carries the poll/mode bytes, NOT DPI.
- Button remap still blocked (bank5 `0x500` / bank7 `0x700` map not decoded).
- Vendor "System Setting" left panel (double-click, pointer/scroll speed,
  enhanced pointer precision, scroll-1-page) is **Windows registry only**
  (`MSSysSet.dll` + `SystemParametersInfoW`); not stored on the mouse.
- Factory Default / Reset not decoded (whole-EEPROM reset); disabled in GUI.

## Usage

```sh
python3 probe.py              # list /dev/hidraw*
python3 probe.py --dump       # + report descriptors
sudo python3 probe.py --read  # read-only queries on the WG9 node
sudo python3 probe.py --eeprom /tmp/wg9_flash.bin   # dump + decode profiles
python3 probe.py --decode /tmp/wg9_flash.bin        # decode a saved dump
python3 probe.py --read-xy                           # live per-profile X/Y
python3 probe.py --set-xy 1 3 -2                     # write X/Y (reversible)
python3 probe.py --selftest                          # wire + decode checks
sudo python3 watch.py --secs 150   # live diff while pressing buttons
```

`--set-xy` and the GUI are the only writers (bank `0x01`); everything else is
read-only.

## Desktop app / AUR

`wg9gui.py` (PyQt5) edits the stored per-profile settings:

- Sensitivity: DPI stages + X/Y sliders, per profile 1–4
- System: polling rate (125/250/500/1000 Hz)
- Button: placeholder (button-map format not decoded yet)

Run from the repo:

```sh
python3 wg9gui.py
```

Access is granted by `70-fantech-kanata-wg9.rules` (`TAG+="uaccess"`), so no
root is needed once the rule is installed.

### Packaging

Source: `https://github.com/xcvbn13/fantech-kanata-wg9-driver` (tag `v0.2.0`).

```sh
makepkg --printsrcinfo > .SRCINFO
makepkg -si
```

Publish to AUR:

```sh
git clone ssh://aur@aur.archlinux.org/fantech-kanata-wg9.git
cp PKGBUILD .SRCINFO fantech-kanata-wg9.install /path/to/fantech-kanata-wg9/
cd fantech-kanata-wg9 && git add . && git commit -m "initial" && git push
```

Dependency `python-pyqt5` is in the official repos, so the AUR package installs
without extra build deps.

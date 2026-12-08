#!/usr/bin/env python3
"""Kanata Wireless WG9 desktop configurator (PyQt5).

Edits the stored per-profile settings in the mouse flash:
  bank6 0x680  X/Y sensitivity (11 levels, -5..+5)
  bank6 0x683  turbo response time (2/65/125/190 ms)
  bank6 0x6e0  6 DPI stages (PAN3610 codes)
  bank5 0x5e0  polling rate (125/250/500/1000 Hz)

Only settings whose wire format is confirmed are exposed. Button remap is
not implemented (button map not fully decoded yet). The vendor's other
"System Setting" sliders (double-click, pointer/scroll speed, enhanced
pointer precision, scroll-1-page) are Windows-only registry settings
(MSSysSet.dll), *not* stored on the mouse, so they are not exposed here.
"""
import glob
import os
import sys

from PyQt5 import QtCore, QtWidgets

import probe

VID, PID = 0x32C2, 0x001A
MAGIC6 = bytes.fromhex("123456789abced99")

DPI_TO_CODE = {v: k for k, v in probe.DPI_CODES.items()}
DPI_CHOICES = sorted(probe.DPI_CODES.values())
POLL_BY_IDX = {v: k for k, v in probe.POLL_CODES.items()}  # index -> wire byte
POLL_HZ = {0: "125 Hz", 1: "250 Hz", 2: "500 Hz", 3: "1000 Hz"}
TURBO_MS = sorted(probe.TURBO_CODES.values())  # 2, 65, 125, 190

STYLE = """
QWidget { background: #0d0d0f; color: #d8d8d8; font-size: 13px; }
QLabel#title { color: #e6e6e6; font-size: 22px; font-weight: bold;
               letter-spacing: 2px; }
QGroupBox { border: 1px solid #3a3a3f; border-radius: 4px; margin-top: 10px;
            padding-top: 8px; font-weight: bold; color: #ff4b4b; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QComboBox { background: #1a1a1e; border: 1px solid #3a3a3f; padding: 2px 6px; }
QPushButton { background: #242428; border: 1px solid #3a3a3f;
              padding: 6px 18px; border-radius: 3px; }
QPushButton:hover { border-color: #ff4b4b; }
QPushButton:disabled { color: #666; }
QSlider::groove:horizontal { height: 4px; background: #2a2a2e; }
QSlider::handle:horizontal { background: #ff4b4b; width: 14px;
                             margin: -6px 0; border-radius: 7px; }
QTabBar::tab { background: #161619; padding: 8px 18px; }
QTabBar::tab:selected { background: #0d0d0f; color: #ff4b4b; }
"""


def find_device():
    """Return the WG9 vendor hidraw node (report id 0x0f), or None."""
    for dev in sorted(glob.glob("/dev/hidraw*")):
        info = probe.hidraw_info(dev)
        if info["vid"] != VID or info["pid"] != PID:
            continue
        desc = probe.read_desc(info["desc"]) if info["desc"] else b""
        if 0x0F in probe.report_ids(desc):
            return dev
    return None


class Device:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def read_banks(self):
        b5 = probe.read_bank(self.fd, 5)
        b6 = probe.read_bank(self.fd, 6)
        self._check(b5, b6)
        return b5, b6

    @staticmethod
    def _check(b5, b6):
        if b6[:8] != MAGIC6:
            raise RuntimeError("bank6 magic mismatch (bad read?)")
        if b5[0xE0] != 0xF0:
            raise RuntimeError("bank5 layout mismatch (bad read?)")

    def write(self, b5, b6):
        self._check(b5, b6)
        probe.write_bank(self.fd, 6, b6)
        probe.write_bank(self.fd, 5, b5)
        return probe.read_bank(self.fd, 5), probe.read_bank(self.fd, 6)


def signed(v):
    return f"{v:+d}" if v else "0"


class Window(QtWidgets.QWidget):
    def __init__(self, dev):
        super().__init__()
        self.dev = dev
        self.b5 = self.b6 = None
        self.setWindowTitle("Kanata Wireless WG9")
        self.setStyleSheet(STYLE)
        self.resize(560, 660)
        self._build()
        if self.dev:
            self.refresh()
        else:
            self.apply_btn.setEnabled(False)
            self.read_btn.setEnabled(False)
            self.status.setText("No WG9 vendor interface found. Install the "
                                "udev rule or grant access to /dev/hidraw*.")

    def _build(self):
        root = QtWidgets.QVBoxLayout(self)
        title = QtWidgets.QLabel("KANATA WIRELESS WG9")
        title.setObjectName("title")
        root.addWidget(title)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Profile"))
        self.profile = QtWidgets.QComboBox()
        self.profile.addItems([f"Profile {i}" for i in range(1, 5)])
        self.profile.currentIndexChanged.connect(self.populate)
        row.addWidget(self.profile)
        row.addStretch(1)
        root.addLayout(row)

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._sens_tab(), "Sensitivity")
        tabs.addTab(self._sys_tab(), "System")
        tabs.addTab(self._btn_tab(), "Button")
        root.addWidget(tabs, 1)

        btns = QtWidgets.QHBoxLayout()
        self.read_btn = QtWidgets.QPushButton("Read")
        self.read_btn.clicked.connect(self.refresh)
        self.apply_btn = QtWidgets.QPushButton("Apply")
        self.apply_btn.clicked.connect(self.apply)
        btns.addStretch(1)
        btns.addWidget(self.read_btn)
        btns.addWidget(self.apply_btn)
        root.addLayout(btns)

        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

    def _sens_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)

        box = QtWidgets.QGroupBox("DPI Setting")
        g = QtWidgets.QGridLayout(box)
        self.dpi_enabled = []
        self.dpi_combo = []
        for i in range(6):
            cb = QtWidgets.QCheckBox(f"DPI #{i + 1}")
            combo = QtWidgets.QComboBox()
            combo.addItems([str(d) for d in DPI_CHOICES])
            cb.toggled.connect(combo.setEnabled)
            g.addWidget(cb, i, 0)
            g.addWidget(combo, i, 1)
            self.dpi_enabled.append(cb)
            self.dpi_combo.append(combo)
        v.addWidget(box)

        box = QtWidgets.QGroupBox("Sensitivity Setting")
        g = QtWidgets.QGridLayout(box)
        self.x = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.y = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.xv = QtWidgets.QLabel("0")
        self.yv = QtWidgets.QLabel("0")
        for s in (self.x, self.y):
            s.setRange(-5, 5)
        self.x.valueChanged.connect(lambda val: self.xv.setText(signed(val)))
        self.y.valueChanged.connect(lambda val: self.yv.setText(signed(val)))
        g.addWidget(QtWidgets.QLabel("X"), 0, 0)
        g.addWidget(self.x, 0, 1)
        g.addWidget(self.xv, 0, 2)
        g.addWidget(QtWidgets.QLabel("Y"), 1, 0)
        g.addWidget(self.y, 1, 1)
        g.addWidget(self.yv, 1, 2)
        v.addWidget(box)
        v.addStretch(1)
        return w

    def _sys_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)

        box = QtWidgets.QGroupBox("Polling Rate")
        g = QtWidgets.QVBoxLayout(box)
        self.poll = []
        group = QtWidgets.QButtonGroup(self)
        for idx in range(4):
            rb = QtWidgets.QRadioButton(POLL_HZ[idx])
            group.addButton(rb, idx)
            g.addWidget(rb)
            self.poll.append(rb)
        v.addWidget(box)

        tbox = QtWidgets.QGroupBox("Turbo Speed")
        tg = QtWidgets.QVBoxLayout(tbox)
        self.turbo = []
        tgroup = QtWidgets.QButtonGroup(self)
        for ms in TURBO_MS:
            rb = QtWidgets.QRadioButton(f"{ms} ms")
            tgroup.addButton(rb, ms)
            tg.addWidget(rb)
            self.turbo.append(rb)
        v.addWidget(tbox)

        reset = QtWidgets.QPushButton("Factory Default / Reset")
        reset.setEnabled(False)
        reset.setToolTip("Belum diimplementasi: factory reset menyentuh seluruh "
                         "profil/EEPROM, belum dipetakan. Sengaja dinonaktifkan "
                         "agar tidak menghapus profil.")
        v.addWidget(reset)

        note = QtWidgets.QLabel(
            "Catatan: Double-Click Speed, Pointer Movement, Horizontal/Vertical "
            "Scrolling, Enhanced Pointer Precision, dan Scroll 1 Page adalah "
            "setting registry Windows (MSSysSet.dll), bukan tersimpan di mouse. "
            "Tidak tersedia di driver Linux ini.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        v.addWidget(note)

        v.addStretch(1)
        return w

    def _btn_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        lbl = QtWidgets.QLabel("Button remap is not implemented in this build.\n"
                               "The button-map wire format is not fully decoded yet.")
        lbl.setWordWrap(True)
        v.addWidget(lbl)
        v.addStretch(1)
        return w

    def populate(self):
        if not self.b6:
            return
        p = self.profile.currentIndex()
        for i in range(6):
            dpi = probe.DPI_CODES.get(self.b6[0xE0 + p * 8 + i])
            on = dpi is not None
            self.dpi_enabled[i].setChecked(on)
            self.dpi_combo[i].setEnabled(on)
            if on:
                self.dpi_combo[i].setCurrentText(str(dpi))
        self.x.setValue(probe.SENS_IDX.get(self.b6[0x80 + p * 0x10], 5) - 5)
        self.y.setValue(probe.SENS_IDX.get(self.b6[0x80 + p * 0x10 + 1], 5) - 5)
        pi = probe.POLL_CODES.get(self.b5[0xE0 + p * 8 + 1], 0)
        self.poll[pi].setChecked(True)
        tm = probe.TURBO_CODES.get(self.b6[0x83 + p * 0x10])
        for rb, ms in zip(self.turbo, TURBO_MS):
            rb.setChecked(ms == tm)

    def refresh(self):
        try:
            self.b5, self.b6 = self.dev.read_banks()
        except Exception as e:
            self.status.setText(f"Read failed: {e}")
            return
        self.populate()
        self.status.setText(f"Read {self.dev.path}: OK")

    def apply(self):
        if not self.dev or not self.b6:
            return
        p = self.profile.currentIndex()
        b5, b6 = bytearray(self.b5), bytearray(self.b6)
        try:
            active = probe.read_active(self.dev.fd)
            for i in range(6):
                if self.dpi_enabled[i].isChecked():
                    dpi = int(self.dpi_combo[i].currentText())
                    b6[0xE0 + p * 8 + i] = DPI_TO_CODE[dpi]
                else:
                    b6[0xE0 + p * 8 + i] = 0xFF
            b6[0x80 + p * 0x10] = probe.SENS_BYTE[self.x.value() + 5]
            b6[0x81 + p * 0x10] = probe.SENS_BYTE[self.y.value() + 5]
            pi = next(i for i in range(4) if self.poll[i].isChecked())
            b5[0xE0 + p * 8 + 1] = POLL_BY_IDX[pi]
            tms = next((ms for rb, ms in zip(self.turbo, TURBO_MS) if rb.isChecked()), None)
            if tms is not None:
                b6[0x83 + p * 0x10] = probe.TURBO_BY_MS[tms]
            nb5, nb6 = self.dev.write(bytes(b5), bytes(b6))
            if active and active[0] == p:
                probe.select_profile(self.dev.fd, p, active[1])
        except Exception as e:
            self.status.setText(f"Apply failed: {e}")
            return
        self.b5, self.b6 = nb5, nb6
        ok = (nb6[0xE0 + p * 8:0xE0 + p * 8 + 6] == b6[0xE0 + p * 8:0xE0 + p * 8 + 6]
              and nb6[0x80 + p * 0x10:0x82 + p * 0x10] == b6[0x80 + p * 0x10:0x82 + p * 0x10]
              and nb6[0x83 + p * 0x10] == b6[0x83 + p * 0x10]
              and nb5[0xE0 + p * 8 + 1] == b5[0xE0 + p * 8 + 1])
        self.status.setText("Applied and verified." if ok
                            else "Applied, but read-back MISMATCH.")


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("kanata-wg9")
    if "--selftest" in sys.argv:
        Window(None)
        print("gui selftest ok")
        return 0
    dev = find_device()
    devobj = None
    if dev:
        try:
            devobj = Device(dev)
        except OSError as e:
            print(f"cannot open {dev}: {e}", file=sys.stderr)
    win = Window(devobj)
    win.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())

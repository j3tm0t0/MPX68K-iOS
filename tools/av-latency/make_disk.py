#!/usr/bin/env python3
"""Builds AVSYNC.XDF, a 2HD boot disk for measuring audio/video latency.

Boot it in drive 0. Once a second the whole screen turns white for 3 frames and,
on the same frame, the OPM keys on an 880 Hz tone (instant attack) for the same
3 frames. Film the device with sound and count the frames between the flash and
the start of the beep.

The program is the boot sector itself (the IPL ROM loads it to $2000 and jumps
there), so no Human68k is needed. There is no 68000 assembler on the build Mac,
so the code is encoded by hand below; tools/av-latency/check_boot.c runs it on
the c68k core and checks what it does.

  python3 tools/av-latency/make_disk.py [output.xdf]
"""
import struct
import sys

ORG = 0x2000

TEXT_PAL0 = 0xE82200   # text palette 0: the backdrop colour
MFP_GPIP = 0xE88001    # bit 4: 1 during the vertical display period
OPM_ADDR = 0xE90001
OPM_DATA = 0xE90003

WHITE = 0xFFFF
BLACK = 0x0000
FLASH_FRAMES = 3
PERIOD_FRAMES = 60

# OPM channel 0: algorithm 7 (every operator a carrier), only M1 audible,
# AR 31 so the tone starts at full level on key on, RR 15 so it stops at once.
OPM_INIT = [
    (0x01, 0x02), (0x01, 0x00),             # LFO reset
    (0x0F, 0x00),                           # noise off
    (0x08, 0x00),                           # channel 0 key off
    (0x20, 0xC7),                           # L+R, FB 0, CON 7
    (0x28, 0x5A),                           # KC: octave 5, A (880 Hz)
    (0x30, 0x00),                           # KF
    (0x38, 0x00),                           # PMS/AMS
    (0x40, 0x01), (0x48, 0x01), (0x50, 0x01), (0x58, 0x01),   # DT1 0, MUL 1
    (0x60, 0x08), (0x68, 0x7F), (0x70, 0x7F), (0x78, 0x7F),   # TL
    (0x80, 0x1F), (0x88, 0x1F), (0x90, 0x1F), (0x98, 0x1F),   # KS 0, AR 31
    (0xA0, 0x00), (0xA8, 0x00), (0xB0, 0x00), (0xB8, 0x00),   # D1R 0
    (0xC0, 0x00), (0xC8, 0x00), (0xD0, 0x00), (0xD8, 0x00),   # D2R 0
    (0xE0, 0x0F), (0xE8, 0x0F), (0xF0, 0x0F), (0xF8, 0x0F),   # D1L 0, RR 15
]


class Asm:
    def __init__(self, org):
        self.org = org
        self.code = bytearray()
        self.labels = {}
        self.fixups = []    # (offset of the displacement, label, size in bytes)

    @property
    def pc(self):
        return self.org + len(self.code)

    def label(self, name):
        self.labels[name] = self.pc

    def w(self, *words):
        for v in words:
            self.code += struct.pack(">H", v & 0xFFFF)

    def l(self, v):
        self.code += struct.pack(">I", v & 0xFFFFFFFF)

    def disp16(self, opcode, target):
        """opcode followed by a 16-bit displacement from the extension word."""
        self.w(opcode)
        self.fixups.append((len(self.code), target, 2))
        self.w(0)

    def disp8(self, opcode, target):
        """Short branch: displacement in the opcode's low byte, from PC+2."""
        self.fixups.append((len(self.code), target, 1))
        self.w(opcode)

    def resolve(self):
        for offset, target, size in self.fixups:
            base = self.org + offset + (2 if size == 1 else 0)
            d = self.labels[target] - base
            if size == 1:
                assert -128 <= d <= 127 and d not in (0, -1), (target, d)
                self.code[offset + 1] = d & 0xFF
            else:
                assert -32768 <= d <= 32767, (target, d)
                self.code[offset:offset + 2] = struct.pack(">h", d)
        return bytes(self.code)


def build():
    a = Asm(ORG)
    a.disp8(0x6000, "start")                    # bra.s start
    a.code += b"AVSYNC\0\0"                     # marker, visible in a hex dump
    a.label("start")
    a.w(0x46FC, 0x2700)                         # move.w #$2700,sr
    a.disp16(0x41FA, "table")                   # lea table(pc),a0
    a.w(0x7E00 | (len(OPM_INIT) - 1))           # moveq #n-1,d7
    a.label("init")
    a.w(0x1218)                                 # move.b (a0)+,d1
    a.w(0x1418)                                 # move.b (a0)+,d2
    a.disp16(0x6100, "opmw")                    # bsr.w opmw
    a.disp16(0x51CF, "init")                    # dbra d7,init

    a.label("main")
    a.w(0x7C00 | (PERIOD_FRAMES - FLASH_FRAMES - 1))   # moveq #n-1,d6
    a.disp16(0x6100, "frames")                  # bsr.w frames
    a.w(0x33FC, WHITE); a.l(TEXT_PAL0)          # move.w #WHITE,TEXT_PAL0
    a.w(0x7208)                                 # moveq #8,d1
    a.w(0x7478)                                 # moveq #$78,d2   all slots, ch 0
    a.disp16(0x6100, "opmw")                    # bsr.w opmw      key on
    a.w(0x7C00 | (FLASH_FRAMES - 1))            # moveq #n-1,d6
    a.disp16(0x6100, "frames")                  # bsr.w frames
    a.w(0x33FC, BLACK); a.l(TEXT_PAL0)          # move.w #BLACK,TEXT_PAL0
    a.w(0x7208)                                 # moveq #8,d1
    a.w(0x7400)                                 # moveq #0,d2
    a.disp16(0x6100, "opmw")                    # bsr.w opmw      key off
    a.disp16(0x6000, "main")                    # bra.w main

    # Waits for d6+1 starts of the vertical display period.
    a.label("frames")
    a.label("vblank")
    a.w(0x0839, 0x0004); a.l(MFP_GPIP)          # btst #4,MFP_GPIP
    a.disp8(0x6600, "vblank")                   # bne.s vblank
    a.label("vdisp")
    a.w(0x0839, 0x0004); a.l(MFP_GPIP)          # btst #4,MFP_GPIP
    a.disp8(0x6700, "vdisp")                    # beq.s vdisp
    a.disp16(0x51CE, "frames")                  # dbra d6,frames
    a.w(0x4E75)                                 # rts

    # Writes d2 to OPM register d1.
    a.label("opmw")
    a.label("busy1")
    a.w(0x4A39); a.l(OPM_DATA)                  # tst.b OPM_DATA
    a.disp8(0x6B00, "busy1")                    # bmi.s busy1
    a.w(0x13C1); a.l(OPM_ADDR)                  # move.b d1,OPM_ADDR
    a.label("busy2")
    a.w(0x4A39); a.l(OPM_DATA)                  # tst.b OPM_DATA
    a.disp8(0x6B00, "busy2")                    # bmi.s busy2
    a.w(0x13C2); a.l(OPM_DATA)                  # move.b d2,OPM_DATA
    a.w(0x4E75)                                 # rts

    a.label("table")
    for reg, data in OPM_INIT:
        a.code += bytes([reg, data])
    return a.resolve()


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "AVSYNC.XDF"
    boot = build()
    assert len(boot) <= 1024, len(boot)
    image = bytearray(77 * 2 * 8 * 1024)        # 2HD: 77 cylinders, 2 heads, 8 x 1024-byte sectors
    image[:len(boot)] = boot
    with open(out, "wb") as f:
        f.write(image)
    with open(out + ".bin", "wb") as f:         # the boot sector alone, for check_boot.c
        f.write(boot)
    print(f"{out}: {len(image)} bytes, boot code {len(boot)} bytes")


if __name__ == "__main__":
    main()

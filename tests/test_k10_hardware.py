import os
import struct
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
from k10_hardware import k10_hardware  # noqa: E402

GPIOA, GPIOB = 0x50000000, 0x50000400


def thumb(*halfwords):
    return struct.pack("<%dH" % len(halfwords), *halfwords)


def service(offset, operation):
    """api->service(operation), the service at an even offset of the API table."""
    return thumb(0x2300 | offset // 2,      # movs r3, #offset / 2
                 0x005B,                    # lsls r3, r3, #1
                 0x58E3,                    # ldr  r3, [r4, r3]
                 0x2000 | operation,        # movs r0, #operation
                 0x4798,                    # blx  r3
                 0x4770)                    # bx   lr


def i2c(port, write, read):
    return thumb(0x4C01,                    # ldr  r4, [pc, #4]
                 0x2000 | write,            # movs r0, #write
                 0x2000 | read,             # movs r0, #read
                 0x4770) + struct.pack("<I", port)


# The same cases as UV Studio's tests/app-submit.test.js.
CASES = {
    "the GPS sentences": (service(412, 8), ["GPS"]),
    "the GPS time zone": (service(412, 9), ["GPS"]),
    "the Bluetooth supply": (service(412, 10), ["Bluetooth"]),
    "another operation of radio_ctl": (service(412, 2), []),
    "gps_position, which a K5Viewer answers on any radio": (service(404, 8), []),
    "an offset made by additions, a call in place of a return": (
        thumb(0x0023, 0x33FF, 0x335D, 0x6C1B, 0x2009, 0x4718), ["GPS"]),
    "the operation lost before the call": (
        thumb(0x23CE, 0x005B, 0x58E3, 0x2008, 0xF000, 0xF800, 0x4798), []),
    "the Si4732": (i2c(GPIOB, 0x22, 0x23), ["Si4732"]),
    "the Si4732, acknowledge bit included": (i2c(GPIOB, 0x45, 0x47), ["Si4732"]),
    "the BK1080, on the same bus": (i2c(GPIOB, 0x80, 0x81), []),
    "a Si4732 added to a UV-K1, on other pins": (i2c(GPIOA, 0x22, 0x23), []),
    "nothing": (thumb(0x4770), []),
}


class K10HardwareTest(unittest.TestCase):
    def test_what_the_code_uses(self):
        for name, (code, expected) in CASES.items():
            with self.subTest(name):
                self.assertEqual(k10_hardware([code]), expected)

    def test_every_part_of_a_paged_app_counts(self):
        parts = [service(412, 10), i2c(GPIOB, 0x22, 0x23), service(412, 8)]
        self.assertEqual(k10_hardware(parts), ["GPS", "Si4732", "Bluetooth"])
        # the address of the port and those of the chip, each in a part of its own: not a driver
        self.assertEqual(k10_hardware([i2c(GPIOB, 0, 0), i2c(0, 0x22, 0x23)]), [])

    def test_any_bytes_can_be_read(self):
        self.assertEqual(k10_hardware([b"", b"\x01", bytes(range(256)) * 16, b"\xff" * 4095]), [])


if __name__ == "__main__":
    unittest.main()

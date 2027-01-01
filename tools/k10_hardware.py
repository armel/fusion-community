"""The hardware only the UV-K10 Pro has, as the code of an app shows it.

Nothing in an app's header says that it needs the GPS, the Si4732 or the
Bluetooth chip. Its code does:
  - the GPS and the Bluetooth are operations of the radio_ctl service, which
    the other radios answer with an error. gps_position does not count: the
    other radios give the position of a connected K5Viewer there;
  - the Si4732 is driven by the app itself, on port B, at its own I2C address.

The code is read in one pass, from its first instruction to its last, with the
constants followed in the registers: enough for what a compiler makes of such
calls, without running anything. An app can hide them, and one that does
without the hardware when it is missing uses it all the same: this warns when
the version is declared for another radio, and decides nothing.

UV Studio's js/app-submit.js does the same (k10Hardware), to tell the author
before the submission: change both together.
"""
import struct

RADIO_CTL = 412                       # offsetof(app_api_t, radio_ctl), app_api.h
# radio_ctl operations: APP_RADIO_GNSS_LINE, APP_RADIO_GNSS_TZ, APP_RADIO_BT_POWER
OPERATIONS = {8: "GPS", 9: "GPS", 10: "Bluetooth"}
GPIOB = range(0x50000400, 0x50000800)
# The Si4732's write and read addresses on the bus, as they are or with the
# acknowledge bit some drivers send along (address << 1 | 1).
SI4732_WRITE, SI4732_READ = {0x22, 0x45}, {0x23, 0x47}
NAMES = ("GPS", "Si4732", "Bluetooth")


def k10_hardware(parts):
    """The names of the UV-K10 Pro hardware that the code uses, in the order of
    NAMES. parts: the blocks of code loaded as one, the root and each leaf of a
    paged app."""
    found = set()
    for part in parts:
        operations, constants, bytes_set = sweep(part)
        found |= {OPERATIONS[n] for n in operations if n in OPERATIONS}
        if any(value in GPIOB for value in constants) and bytes_set & SI4732_WRITE and bytes_set & SI4732_READ:
            found.add("Si4732")
    return [name for name in NAMES if name in found]


def sweep(code):
    """What a block of Thumb code does: the operations it asks radio_ctl for,
    the 32-bit constants it makes or loads, the bytes it sets in a register.

    A register holds an int, a known constant; ("at", n), an unknown address
    plus n; ("service", n), what was loaded from there, a service of the API
    when it is called; or None."""
    half = struct.unpack("<%dH" % (len(code) // 2), code[:len(code) // 2 * 2])
    registers = [None] * 16
    operations, constants, bytes_set = set(), set(), set()

    def plus(value, n):
        if isinstance(value, int):
            return (value + n) & 0xFFFFFFFF
        return ("at", n + (value[1] if value and value[0] == "at" else 0))

    def put(register, value):
        registers[register] = value
        if isinstance(value, int):
            constants.add(value)

    def load(register, base, n):
        put(register, None if isinstance(base, int) else ("service", plus(base, n)[1]))

    def call(target):
        if registers[target] == ("service", RADIO_CTL) and isinstance(registers[0], int):
            operations.add(registers[0])

    def forget(names):
        for register in names:
            registers[register] = None

    scratch = (0, 1, 2, 3, 12)        # what a called function may change
    i = 0
    while i < len(half):
        op = half[i]
        low, mid, high, byte = op & 7, op >> 3 & 7, op >> 8 & 7, op & 0xFF
        five, seven = op >> 11, op >> 9
        if five == 0b00100:                               # movs rd, #imm
            put(high, byte)
            bytes_set.add(byte)
        elif five == 0b00000:                             # lsls rd, rm, #n (movs when 0)
            value, n = registers[mid], op >> 6 & 31
            put(low, (value << n) & 0xFFFFFFFF if isinstance(value, int) else value if n == 0 else None)
        elif five == 0b00110:                             # adds rd, #imm
            put(high, plus(registers[high], byte))
        elif five == 0b00111:                             # subs rd, #imm
            put(high, plus(registers[high], -byte))
        elif seven == 0b0001110:                          # adds rd, rn, #imm
            put(low, plus(registers[mid], op >> 6 & 7))
        elif seven == 0b0001100:                          # adds rd, rn, rm
            a, b = registers[mid], registers[op >> 6 & 7]
            put(low, plus(a, b) if isinstance(b, int) else plus(b, a) if isinstance(a, int) else None)
        elif five == 0b01001:                             # ldr rd, [pc, #imm]
            at = (i * 2 + 4 & ~3) + byte * 4
            put(high, struct.unpack_from("<I", code, at)[0] if at + 4 <= len(code) else None)
        elif five == 0b01101:                             # ldr rt, [rn, #imm]
            load(low, registers[mid], (op >> 6 & 31) * 4)
        elif seven == 0b0101100:                          # ldr rt, [rn, rm]
            a, b = registers[mid], registers[op >> 6 & 7]
            if isinstance(a, int):
                a, b = b, a
            if isinstance(b, int):
                load(low, a, b)
            else:
                put(low, None)
        elif op >> 8 == 0b01000110:                       # mov rd, rm
            registers[low | op >> 4 & 8] = registers[op >> 3 & 15]
        elif op >> 7 == 0b010001111:                      # blx rm
            call(op >> 3 & 15)
            forget(scratch)
        elif op >> 7 == 0b010001110:                      # bx rm: a return, or a call in its place
            call(op >> 3 & 15)
            forget(range(16))
        elif op >> 9 == 0b1011110:                        # pop
            forget([n for n in range(8) if op >> n & 1] if not op & 0x100 else range(16))
        elif five == 0b11110:                             # bl, and the other 32-bit instructions
            forget(scratch)
            i += 1
        elif five in (0b01000, 0b00001, 0b00010, 0b00011, 0b01011, 0b01111, 0b10001) or seven == 0b0101011:
            registers[low] = None                         # a computation, or a load of another kind
        elif five in (0b10011, 0b10100, 0b10101):         # ldr rd, [sp], add rd, pc or sp
            registers[high] = None
        i += 1
    return operations, constants, bytes_set

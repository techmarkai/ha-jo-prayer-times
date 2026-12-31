"""BTRP prayer-table codec for the MasjedTech / Techmark ESP32 relay controller.

Format verified against the 10 tables dumped from the live device (LittleFS
partition @ 0x290000).  Each tableNN.bin is exactly 5218 bytes:

    off 0    4B   magic  b"BTRP"
    off 4    4B   uint32 LE  version (observed: 3)
    off 8    2B   uint16 LE  row count (observed: 365)
    off 10   1B   uint8      schema byte, constant 0x03 in every device table
    off 11   -    UTF-8 city name, NUL-terminated, zero-padded to off 108
    off 108  -    rows: row_count * 14 bytes

    row = uint8 month, uint8 day, 6 * uint16 LE minutes-past-midnight
          in prayer order: Fajr, Shuruq, Dhuhr, Asr, Maghrib, Isha

The device keeps a `.bin.good` backup alongside each table and a `.meta`
sidecar (`id=`, `country=`, `city=`, `version=`).
"""
import struct

MAGIC = b"BTRP"
SCHEMA = 3
HEADER_LEN = 108
ROW_LEN = 14
PRAYERS = ["Fajr", "Shuruq", "Dhuhr", "Asr", "Maghrib", "Isha"]


def decode(blob):
    """bytes -> (version, city, [(month, day, [6 minutes]), ...])"""
    if blob[:4] != MAGIC:
        raise ValueError("not a BTRP table")
    version, = struct.unpack("<I", blob[4:8])
    rows, = struct.unpack("<H", blob[8:10])
    end = blob.index(b"\x00", 11)
    city = blob[11:end].decode("utf-8")
    out = []
    for i in range(rows):
        r = blob[HEADER_LEN + i * ROW_LEN:][:ROW_LEN]
        out.append((r[0], r[1], list(struct.unpack("<6H", r[2:14]))))
    return version, city, out


def encode(version, city, rows):
    """Inverse of decode(). Produces a byte-identical table."""
    name = city.encode("utf-8")
    head = MAGIC + struct.pack("<IHB", version, len(rows), SCHEMA) + name
    head += b"\x00" * (HEADER_LEN - len(head))
    body = b"".join(struct.pack("<BB6H", m, d, *t) for m, d, t in rows)
    return head + body


def to_csv(blob, year=2026):
    _, _, rows = decode(blob)
    lines = ["date," + ",".join(PRAYERS)]
    for m, d, t in rows:
        times = ",".join("%02d:%02d" % (v // 60, v % 60) for v in t)
        lines.append("%04d-%02d-%02d,%s" % (year, m, d, times))
    return "\n".join(lines) + "\n"


def from_csv(text, city, version=3):
    rows = []
    for line in text.strip().splitlines()[1:]:
        parts = [p.strip() for p in line.split(",")]
        _, m, d = parts[0].split("-")
        mins = []
        for p in parts[1:7]:
            hh, mm = p.split(":")
            mins.append(int(hh) * 60 + int(mm))
        rows.append((int(m), int(d), mins))
    return encode(version, city, rows)


def _selfcheck():
    import glob, os
    here = os.path.dirname(os.path.abspath(__file__))
    found = sorted(glob.glob(os.path.join(here, "..", "extracted", "table*.bin")))
    if found:
        for path in found:
            blob = open(path, "rb").read()
            v, city, rows = decode(blob)
            assert encode(v, city, rows) == blob, "round-trip differs: " + path
        print("round-trip OK on %d real device tables" % len(found))

    # synthetic round-trip: works with no device files present
    rows = [(1, 1, [309, 390, 700, 865, 1010, 1090]),
            (12, 31, [309, 390, 700, 864, 1009, 1090])]
    blob = encode(3, "عمان", rows)
    assert len(blob) == HEADER_LEN + 2 * ROW_LEN
    v, city, back = decode(blob)
    assert (v, city, back) == (3, "عمان", rows), back
    csv = to_csv(blob)
    assert csv.splitlines()[1] == "2026-01-01,05:09,06:30,11:40,14:25,16:50,18:10"
    assert from_csv(csv, "عمان") == blob
    print("synthetic round-trip OK")


if __name__ == "__main__":
    _selfcheck()

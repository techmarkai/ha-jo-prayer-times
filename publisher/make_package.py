"""Build a local-upload package from a built release.

The device's manual upload route takes ONE file, not a table:

    [4-byte little-endian manifest length][manifest JSON][BTRP payload]

That shape is not arbitrary. A bare table carries no counter and no declared
digest, so installing one would mean synthesizing both - which is exactly the
gate bypass the counter and SHA-256 rules exist to prevent. By carrying the
real manifest, an uploaded package passes the SAME frozen validation a
downloaded one does: schema, counter, region, path, size, SHA-256, BTRP.

This tool only reshapes bytes that release.py already produced and verified. It
signs nothing, mints no counter and edits no table - if the release is wrong,
the package is wrong in exactly the same way, and the device refuses both.

    python belal/tools/make_package.py --dist <dist> --region jordan.amman \\
           --out amman.belal
"""
import argparse
import hashlib
import json
import os
import struct
import sys
import zipfile


def build(dist_dir, region, out_path):
    man_path = os.path.join(dist_dir, "manifest.json")
    if not os.path.exists(man_path):
        sys.exit("no manifest.json in %s - build the release first" % dist_dir)

    raw = open(man_path, "rb").read()
    man = json.loads(raw.decode("utf-8"))

    entry = man.get("tables", {}).get(region)
    if entry is None:
        sys.exit("release has no table for %r; it has: %s"
                 % (region, ", ".join(sorted(man.get("tables", {})))))

    payload_path = os.path.join(dist_dir, entry["path"])
    if not os.path.exists(payload_path):
        sys.exit("manifest names %s but that file is missing" % entry["path"])
    payload = open(payload_path, "rb").read()

    # Verify before shipping, not after. A package that fails here would be
    # refused by the device anyway; failing on the publisher's machine is where
    # a person can still do something about it.
    digest = hashlib.sha256(payload).hexdigest()
    if digest != entry["sha256"]:
        sys.exit("payload digest %s does not match the manifest (%s)"
                 % (digest, entry["sha256"]))
    if len(payload) != entry["size"]:
        sys.exit("payload is %d bytes, manifest declares %d"
                 % (len(payload), entry["size"]))

    # The manifest is embedded WHOLE and unmodified. Trimming it to one region
    # would change the bytes the device validates, and the device validates the
    # manifest it is given - not one this tool invented.
    blob = struct.pack("<I", len(raw)) + raw + payload
    with open(out_path, "wb") as fh:
        fh.write(blob)

    print("package: %s" % out_path)
    print("  region   : %s" % region)
    print("  counter  : %s" % man.get("counter"))
    print("  year     : %s" % entry.get("year"))
    print("  sha256   : %s" % digest)
    print("  manifest : %d bytes" % len(raw))
    print("  payload  : %d bytes" % len(payload))
    print("  total    : %d bytes" % len(blob))
    return blob


# What the mosque reads. Six steps and nothing else: no Python, no GitHub, no
# command line, no mention of BTRP, counters or hashes. Someone who has never
# seen this device should be able to follow it.
README = """تحديث جداول أوقات الصلاة - جهاز بلال

هذه حزمة تحديث معتمدة لجداول أوقات الصلاة.

الخطوات:

١- افتح لوحة إدارة بلال من المتصفح.
٢- ادخل إلى «الجداول السنوية».
٣- اختر هذا الملف من زر «اختيار حزمة التحديث».
٤- انتظر حتى ينتهي التحقق من الحزمة.
٥- راجع المنطقة والسنة والإصدار، ثم اضغط «تثبيت التحديث».
٦- انتظر حتى تظهر رسالة اكتمال التثبيت.

ملاحظات:

- لا تفصل الكهرباء عن الجهاز أثناء التثبيت.
- يختار الجهاز جدول منطقته تلقائياً من هذه الحزمة.
- إن رفض الجهاز الحزمة فلن يتغيّر الجدول الحالي، ويستمر الأذان كالمعتاد.
"""


def bundle(dist_dir, out_path):
    """One zip for every mosque: the manifest, every table, and instructions."""
    man_path = os.path.join(dist_dir, "manifest.json")
    if not os.path.exists(man_path):
        sys.exit("no manifest.json in %s - build the release first" % dist_dir)

    raw = open(man_path, "rb").read()
    man = json.loads(raw.decode("utf-8"))
    tables = man.get("tables") or {}
    if not tables:
        sys.exit("manifest declares no tables")

    # Verify EVERY table before shipping. A bundle is sent to many mosques at
    # once; a bad entry found on the publisher's machine costs a minute, and
    # one found in the field costs a mosque its prayer times.
    members = []
    years = set()
    for region in sorted(tables):
        entry = tables[region]
        payload_path = os.path.join(dist_dir, entry["path"])
        if not os.path.exists(payload_path):
            sys.exit("manifest names %s but that file is missing"
                     % entry["path"])
        payload = open(payload_path, "rb").read()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != entry["sha256"]:
            sys.exit("%s: payload digest %s does not match the manifest (%s)"
                     % (region, digest, entry["sha256"]))
        if len(payload) != entry["size"]:
            sys.exit("%s: payload is %d bytes, manifest declares %d"
                     % (region, len(payload), entry["size"]))
        years.add(entry["year"])
        members.append((entry["path"], payload))

    # ZIP_STORED: the browser reads this over the device's own access point,
    # with no internet and therefore no decompressor to fetch.
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", raw)
        for path, payload in members:
            z.writestr(path, payload)
        z.writestr("README.txt", README.encode("utf-8-sig"))

    print("bundle: %s" % out_path)
    print("  counter : %s" % man.get("counter"))
    print("  years   : %s" % ", ".join(str(y) for y in sorted(years)))
    print("  regions : %d" % len(members))
    print("  size    : %d bytes" % os.path.getsize(out_path))
    for path, payload in members:
        print("    %-58s %d bytes" % (path, len(payload)))
    return out_path


def suggested_name(dist_dir):
    man = json.loads(open(os.path.join(dist_dir, "manifest.json"),
                          "rb").read().decode("utf-8"))
    years = {e["year"] for e in (man.get("tables") or {}).values()}
    year = sorted(years)[0] if years else "unknown"
    return "Belal-Prayer-Tables-%s-%s.zip" % (year, man.get("counter"))


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Build a Belal local-upload package")
    ap.add_argument("--dist", required=True, help="a built release directory")
    ap.add_argument("--region", help="single-region device package, e.g. jordan.amman")
    ap.add_argument("--bundle", action="store_true",
                    help="the customer zip: manifest + every table + README")
    ap.add_argument("--out", help="output file; defaults to the suggested "
                                  "bundle name")
    args = ap.parse_args(argv)

    if args.bundle == bool(args.region):
        sys.exit("choose exactly one of --bundle or --region")

    if args.bundle:
        out = args.out or suggested_name(args.dist)
        bundle(args.dist, out)
    else:
        if not args.out:
            sys.exit("--region needs --out")
        build(args.dist, args.region, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

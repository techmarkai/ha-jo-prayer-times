"""Build a Belal release.

Pipeline position:

    fetch_awqaf.py -> [THIS] -> verify_release.py -> manual upload

The scraped Awqaf CSVs are used AS PUBLISHED. Belal's canonical civil-time
basis is Jordan local time (UTC+3), which is what the Ministry publishes and
what the device clock runs on, so there is no conversion step - see
TIME-BASIS-DECISION.md.

Every guardrail runs before anything is written. A failed guardrail aborts the
build with a non-zero exit. There is no blanket override flag: a genuine
Ministry correction is admitted through an acknowledgement file naming each
affected date and its expected delta, so the deviation lands in git as a
reviewable artifact instead of being typed as a flag under time pressure.
"""
import argparse
import datetime
import glob
import os
import sys

import guardrails
import manifest as manifest_mod
import table_codec

REGION_PREFIX = "jordan."

# The BTRP header embeds the Arabic city name, so packing with anything else
# produces a different file. These are the exact names read back out of the ten
# tables on the device - do not "tidy" them. A region without an entry here is
# a hard build failure, because guessing would silently ship a table whose
# header does not match what the panel displays.
CITY_NAMES = {
    "jordan.amman": "عمان",
    "jordan.azraq": "الأزرق",
    "jordan.irbid": "إربد",
    "jordan.central-aghwar": "الأغوار الوسطى",
    "jordan.northern-aghwar": "الأغوار الشمالية",
    "jordan.jerash-ajloun": "جرش وعجلون",
    "jordan.karak": "الكرك",
    "jordan.maan": "معان",
    "jordan.mafraq": "المفرق",
    "jordan.tafila": "الطفيلة",
    "jordan.aqaba": "العقبة",
    "jordan.dhiban": "ذيبان",
    "jordan.shobak-petra": "الشوبك والبتراء",
    "jordan.dhulail-hashimiya": "الظليل والهاشمية",
    "jordan.ruwaished": "الرويشد",
    "jordan.jerusalem": "القدس",
}


def _region_id(csv_path):
    """belal/data/jordan.amman.csv -> jordan.amman"""
    return os.path.splitext(os.path.basename(csv_path))[0]


def _fail(message):
    sys.exit("belal release aborted: " + message)


def _match_raw(raw_dir, region):
    """Awqaf filenames may be longer than the device region id.

    'jordan.amman' matches 'jordan.amman-balqa-zarqa-madaba.csv'.
    """
    exact = os.path.join(raw_dir, region + ".csv")
    if os.path.exists(exact):
        return exact
    hits = sorted(glob.glob(os.path.join(raw_dir, region + "*.csv")))
    return hits[0] if len(hits) == 1 else None


def build_release(shifted_dir, year, out_dir, state_path,
                  raw_dir=None, prev_dir=None, ack_path=None, published=None,
                  live_counters=None):
    """Validate, pack, write. Returns the manifest dict.

    There is no signing step and no key: Belal does not authenticate
    releases. Integrity between the manifest and the payload is the
    SHA-256 in each entry, and the content-addressed path carries the same
    digest so the two cannot disagree silently.
    """
    published = published or (datetime.datetime.now(datetime.timezone.utc)
                              .strftime("%Y-%m-%dT%H:%M:%SZ"))
    csvs = sorted(glob.glob(os.path.join(shifted_dir, REGION_PREFIX + "*.csv")))
    if not csvs:
        _fail("no region CSVs found in %s" % shifted_dir)

    ack_doc = None
    if ack_path:
        try:
            ack_doc = guardrails.load_ack(ack_path)
        except (ValueError, OSError) as e:
            _fail("acknowledgement file unusable: %s" % e)
        if int(ack_doc.get("year", year)) != int(year):
            _fail("acknowledgement file is for year %r, building %d"
                  % (ack_doc.get("year"), year))

    os.makedirs(os.path.join(out_dir, "tables", str(year)), exist_ok=True)

    entries = {}
    used_ack = set()
    for csv_path in csvs:
        region = _region_id(csv_path)

        try:
            days = guardrails.load_csv(csv_path)
        except ValueError as e:
            _fail(str(e))

        errs = guardrails.check_structural(days, year)
        if errs:
            _fail("%s failed structural checks: %s" % (region, errs[0]))

        if raw_dir:
            raw_path = _match_raw(raw_dir, region)
            if raw_path is None:
                _fail("no raw scrape found for %s in %s" % (region, raw_dir))
            try:
                raw_days = guardrails.load_csv(raw_path)
            except ValueError as e:
                _fail(str(e))
            errs = guardrails.check_basis(raw_days, days,
                                          guardrails.BASIS_OFFSET_MIN)
            if errs:
                _fail("%s failed the time-basis assertion (expected Jordan "
                      "local UTC+3, unconverted): %s" % (region, errs[0]))

        if prev_dir:
            prev_path = os.path.join(prev_dir, region + ".csv")
            if not os.path.exists(prev_path):
                # Never skip silently: a renamed region would quietly disable
                # the most valuable guardrail in the pipeline.
                _fail("cross-year check requested but %s has no previous-year "
                      "file at %s" % (region, prev_path))
            try:
                prev_days = guardrails.load_csv(prev_path)
            except ValueError as e:
                _fail(str(e))
            violations = guardrails.cross_year_violations(days, prev_days)
            errs, used = guardrails.reconcile_ack(violations, ack_doc, region,
                                                  year)
            used_ack |= used
            if errs:
                _fail("%s failed the cross-year check: %s" % (region, errs[0]))

        city = CITY_NAMES.get(region)
        if city is None:
            _fail("no Arabic city name known for %s - add it to CITY_NAMES "
                  "in release.py, taken from the device's own table header"
                  % region)

        with open(csv_path, encoding="utf-8") as fh:
            blob = table_codec.from_csv(fh.read(), city)

        digest = manifest_mod.sha256_bytes(blob)
        rel = manifest_mod.content_path(year, region, digest)
        bad = manifest_mod.path_error(rel)
        if bad:
            _fail("generated payload path is invalid (%s): %s" % (bad, rel))
        abs_path = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        with open(abs_path, "wb") as fh:
            fh.write(blob)
        entries[region] = manifest_mod.table_entry(abs_path, year, rel)

    if ack_doc is not None:
        unused = guardrails.all_ack_keys(ack_doc, year) - used_ack
        if unused:
            _fail("acknowledgement file has %d unused entries, first %s - a "
                  "stale approval must not linger" % (len(unused),
                                                      sorted(unused)[0]))

    floor = manifest_mod.read_floor(state_path)
    counter = manifest_mod.next_counter(live_counters or [], floor)

    m = manifest_mod.build_manifest(counter, published, entries)
    body = manifest_mod.manifest_bytes(m)


    with open(os.path.join(out_dir, "manifest.json"), "wb") as fh:
        fh.write(body)

    manifest_mod.write_floor(state_path, counter)
    return m


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a Belal release")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--year", type=int, required=True)
    b.add_argument("--shifted", required=True,
                   help="directory of device tables, in Jordan local time "
                        "(UTC+3) - identical to the raw Awqaf scrape")
    b.add_argument("--out", required=True)
    b.add_argument("--state", default="release-state.json",
                   help="durable local counter floor")
    b.add_argument("--raw", help="directory of raw Awqaf CSVs, enables the "
                                 "time-basis assertion")
    b.add_argument("--prev", help="previous year's shifted CSVs, enables the "
                                  "cross-year check")
    b.add_argument("--ack", help="acknowledgement file admitting specific "
                                 "cross-year deviations")
    b.add_argument("--live-counter", type=int, action="append", default=[],
                   help="counter currently published on a mirror; repeat per "
                        "mirror. The new counter is max(these, floor) + 1.")
    args = ap.parse_args(argv)

    m = build_release(args.shifted, args.year, args.out, args.state,
                      raw_dir=args.raw, prev_dir=args.prev, ack_path=args.ack,
                      live_counters=args.live_counter)
    print("built release counter=%d tables=%d -> %s"
          % (m["counter"], len(m["tables"]), args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

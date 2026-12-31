"""Import one year of Awqaf times from techmarkai/ha-jo-prayer-times.

That repo's GitHub Action re-scrapes the Ministry site every January (and
monthly for corrections) and commits per-city JSON. This turns it into the
shifted CSVs release.py already consumes, replacing the fetch_awqaf.py step:

    import_jo_times.py -> release.py -> verify_release.py -> push to belal-dist

Devices then pick the new table up through their existing updater. Nothing on
the device changes.

Usage:
    python tools/import_jo_times.py --year 2027 --out ../jo_2027 --ref <commit-sha>
    python tools/import_jo_times.py --selftest

TRUST. The source is a third-party repository, and its times end up calling
the adhan. Pin --ref to a commit you have reviewed (the default, main, can
change under you). Then build with release.py --prev last year's CSVs, so
its guardrails refuse any day that moved more than 10 minutes, and publish
by hand only after that passes.

A city whose year is incomplete is a hard failure: BTRP needs every day, and
upstream publishes partial years (2026 starts on 20 Oct there).
"""
import argparse, calendar, csv, json, os, re, sys, urllib.request

from fetch_awqaf import CITIES

RAW = ("https://raw.githubusercontent.com/techmarkai/ha-jo-prayer-times/{ref}/"
       "custom_components/jo_prayer_times/data/{city}.json")
HEADER = ["date", "Fajr", "Shuruq", "Dhuhr", "Asr", "Maghrib", "Isha"]


def region_for(city_id):
    # Awqaf value 1 covers the capital; Belal has always called it jordan.amman.
    return "jordan.amman" if city_id == 1 else "jordan." + CITIES[city_id][0]


def rows_for_year(data, year):
    """{'YYYY-MM-DD': [6 x 'HH:MM']} -> sorted rows for `year`, or raise."""
    rows = sorted((d, t) for d, t in data.items() if d.startswith(f"{year}-"))
    want = 366 if calendar.isleap(year) else 365
    if len(rows) != want:
        raise ValueError(f"{len(rows)} of {want} days for {year}")
    for d, t in rows:
        if len(t) != 6:
            raise ValueError(f"{d}: expected 6 times, got {len(t)}")
        mins = []
        for v in t:
            if not (isinstance(v, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v)):
                raise ValueError(f"{d}: bad time {v!r}")
            mins.append(int(v[:2]) * 60 + int(v[3:]))
        if mins != sorted(set(mins)):
            raise ValueError(f"{d}: times not strictly ascending: {t}")
    return [[d, *t] for d, t in rows]


def fetch(city_id, ref="main"):
    with urllib.request.urlopen(RAW.format(ref=ref, city=city_id), timeout=30) as r:
        return json.load(r)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int)
    ap.add_argument("--out")
    ap.add_argument("--ref", default="main",
                    help="ha-jo commit SHA to read (pin a reviewed one)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not (a.year and a.out):
        ap.error("--year and --out are required")

    os.makedirs(a.out, exist_ok=True)
    failed = []
    for city_id in CITIES:
        if city_id == 33:          # Jerusalem: listed upstream, no data there
            continue
        region = region_for(city_id)
        try:
            rows = rows_for_year(fetch(city_id, a.ref), a.year)
        except Exception as e:     # one bad city must not hide the others
            failed.append(f"{region}: {e}")
            continue
        with open(os.path.join(a.out, region + ".csv"), "w", newline="",
                  encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(HEADER)
            w.writerows(rows)
        print(f"ok   {region}  {len(rows)} days")
    if a.ref == "main":
        print("WARNING: read from ha-jo main, not a pinned commit (--ref)",
              file=sys.stderr)
    for msg in failed:
        print("FAIL", msg, file=sys.stderr)
    return 1 if failed else 0


def selftest():
    full = {f"2027-{m:02d}-{d:02d}": ["05:00", "06:00", "12:00", "15:00", "18:00", "19:00"]
            for m in range(1, 13) for d in range(1, calendar.monthrange(2027, m)[1] + 1)}
    full["2026-12-31"] = full["2027-01-01"]
    rows = rows_for_year(full, 2027)
    assert len(rows) == 365 and rows[0][0] == "2027-01-01" and rows[-1][0] == "2027-12-31"
    del full["2027-06-15"]
    try:
        rows_for_year(full, 2027)
        raise AssertionError("partial year accepted")
    except ValueError:
        pass
    full["2027-06-15"] = ["05:00", "06:00", "12:00", "15:00", "18:00", "19:00"]
    for bad in (["05:00", "06:00", "12:00", "15:00", "19:00", "18:00"],
                ["05:00", "06:00", "12:00", "15:00", "18:00", "7pm"]):
        full["2027-03-03"] = bad
        try:
            rows_for_year(full, 2027)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass
    assert region_for(1) == "jordan.amman" and region_for(2) == "jordan.irbid"
    print("selftest ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

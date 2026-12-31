"""Build the coming year's release straight into a belal-dist checkout.

    publish_year.py --dist-repo <path to belal-dist> [--today YYYY-MM-DD]

Unattended: .github/workflows/publish-tables.yml runs it on 31 December and
commits whatever it wrote. It writes nothing unless every check passes, and
it never pushes by itself.

It also writes gaten/packages/Belal-Prayer-Tables-<year>-<counter>.zip, the
file an operator uploads by hand at a site with no internet, and the same
bytes as Belal-Prayer-Tables-latest.zip so the download link never changes.

On 31 December it builds next year; on any other day, the current one. It does
nothing once the live manifest already carries that year.
"""
import argparse
import calendar
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile

import import_jo_times
import make_package
import release
import table_codec
import verify_release

HAJO = "https://github.com/techmarkai/ha-jo-prayer-times"
# 2027 is published by hand; unattended publishing starts with 2028.
FIRST_AUTO_YEAR = 2028
NO_SOURCE = {"jordan.jerusalem"}      # ha-jo has no data for it


def target_year(today):
    return today.year + 1 if (today.month, today.day) == (12, 31) else today.year


def amman_today():
    return datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=3))).date()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist-repo", required=True)
    ap.add_argument("--today", type=datetime.date.fromisoformat)
    ap.add_argument("--first-year", type=int, default=FIRST_AUTO_YEAR,
                    help="only the rehearsal lowers this")
    ap.add_argument("--folder", default="gaten",
                    help="release folder inside the repository")
    a = ap.parse_args(argv)

    year = target_year(a.today or amman_today())
    if year < a.first_year:
        print("nothing to do: automatic publishing starts at %d"
              % a.first_year)
        return 0
    gaten = os.path.join(a.dist_repo, a.folder)
    with open(os.path.join(gaten, "manifest.json"), encoding="utf-8") as fh:
        live = json.load(fh)
    if all(t["year"] == year for t in live["tables"].values()):
        print("nothing to do: %d is already published" % year)
        return 0

    # Pin the commit so every region is read from the same snapshot.
    ref = subprocess.check_output(
        ["git", "ls-remote", HAJO, "refs/heads/main"], text=True).split()[0]

    with tempfile.TemporaryDirectory() as tmp:
        new, prev, out = (os.path.join(tmp, d) for d in ("new", "prev", "out"))
        if import_jo_times.main(["--year", str(year), "--out", new,
                                 "--ref", ref]):
            sys.exit("publish aborted: ha-jo does not have all of %d" % year)

        built = {f[:-4] for f in os.listdir(new)}
        lost = set(live["tables"]) - built - NO_SOURCE
        if lost:
            sys.exit("publish aborted: regions would disappear: %s"
                     % ", ".join(sorted(lost)))

        # Cross-year check against what devices are running right now.
        os.makedirs(prev)
        for region, entry in live["tables"].items():
            if region not in built:
                continue
            if entry["year"] != year - 1:
                sys.exit("publish aborted: live %s is %d, cannot check %d "
                         "against it" % (region, entry["year"], year))
            with open(os.path.join(gaten, entry["path"]), "rb") as fh:
                text = table_codec.to_csv(fh.read(), year - 1)
            if calendar.isleap(year):
                # The year before has no 29 February, and the cross-year check
                # skips a date it cannot pair. Compare it with 28 February.
                feb28 = next(l for l in text.splitlines()
                             if l.startswith("%d-02-28," % (year - 1)))
                text += feb28.replace("-02-28,", "-02-29,") + "\n"
            with open(os.path.join(prev, region + ".csv"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(text)

        # live + 1 as a "seen" counter, so the result is live + 2: stays above
        # a manual-upload package built one past the published release.
        release.build_release(
            new, year, out, os.path.join(tmp, "state.json"), prev_dir=prev,
            live_counters=[live["counter"] + 1])
        errs = verify_release.verify_dist(out)
        if errs:
            sys.exit("publish aborted: %s" % errs[0])

        shutil.copytree(os.path.join(out, "tables"),
                        os.path.join(gaten, "tables"), dirs_exist_ok=True)
        shutil.copyfile(os.path.join(out, "manifest.json"),
                        os.path.join(gaten, "manifest.json"))
        packages = (os.path.join(gaten, "packages") if a.folder == "gaten"
                    else gaten)
        os.makedirs(packages, exist_ok=True)
        package = os.path.join(packages, make_package.suggested_name(out))
        make_package.bundle(out, package)
        shutil.copyfile(package, os.path.join(
            packages, "Belal-Prayer-Tables-latest.zip"))

    print("wrote %d from ha-jo %s into %s" % (year, ref, gaten))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

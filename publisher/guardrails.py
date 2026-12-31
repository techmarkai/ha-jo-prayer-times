"""Everything that must pass before a Belal release is published.

These checks exist because the failure they prevent is a loudspeaker calling
people to prayer at the wrong time. They run on every release and they are
cheap; there is no reason to skip any of them.

There is no blanket override. A genuine Ministry correction larger than the
cross-year limit is admitted through an acknowledgement file that must name
each affected date and its expected delta - see load_ack(). That makes a
deviation a reviewable artifact in git rather than a flag typed under pressure.
"""
import json

from table_codec import PRAYERS

MDAYS = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
ACK_SCHEMA = 1
ACK_DELTA_TOLERANCE = 1          # minutes

# THE APPROVED TIME BASIS.
#
# Belal's canonical civil-time basis is Jordan local time, UTC+3. The Ministry
# publishes in it, the DS3231 stores it, the scheduler compares against it and
# the Screen displays it. The published-to-device conversion is therefore the
# identity, and this constant is 0 rather than absent so that the expectation
# is stated somewhere a reader can find it.
#
# It was -60 until 2026-09-11. See TIME-BASIS-DECISION.md.
BASIS_OFFSET_MIN = 0


def is_leap(year):
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def days_in_year(year):
    return 366 if is_leap(year) else 365


def load_csv(path):
    """Read a prayer CSV into {(month, day): [six minute values]}.

    Raises on a duplicate date. A dict would silently keep the last row, and
    the row-count check would then report the wrong cause - "missing 12-31"
    when the real fault is a duplicated 01-01, sending the operator hunting in
    the wrong place.
    """
    out = {}
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().strip().splitlines()
    for line in lines[1:]:
        cells = [c.strip() for c in line.split(",")]
        _, mo, da = cells[0].split("-")
        key = (int(mo), int(da))
        if key in out:
            raise ValueError("duplicate date %02d-%02d in %s"
                             % (key[0], key[1], path))
        times = []
        for cell in cells[1:7]:
            hh, mm = cell.split(":")
            times.append(int(hh) * 60 + int(mm))
        out[key] = times
    return out


def check_structural(days, year):
    """Row count, completeness, ordering and range."""
    errs = []
    expected = days_in_year(year)
    if len(days) != expected:
        errs.append("row count is %d, expected %d for %d"
                    % (len(days), expected, year))

    for mo in range(1, 13):
        last = MDAYS[mo - 1] + (1 if (mo == 2 and is_leap(year)) else 0)
        for da in range(1, last + 1):
            if (mo, da) not in days:
                errs.append("missing date %02d-%02d" % (mo, da))

    for (mo, da), times in sorted(days.items()):
        if len(times) != len(PRAYERS):
            errs.append("%02d-%02d has %d times, expected %d"
                        % (mo, da, len(times), len(PRAYERS)))
            continue
        if any(not 0 <= v < 1440 for v in times):
            errs.append("%02d-%02d has a time out of range" % (mo, da))
        elif times != sorted(times) or len(set(times)) != len(times):
            errs.append("%02d-%02d is not strictly ascending" % (mo, da))
    return errs


def cross_year_violations(new_days, prev_days, max_delta=10):
    """-> [{"month", "day", "prayer", "delta"}] for values that moved too far.

    Prayer times move only a few minutes between years. This is the check that
    catches a wrong timezone, a mis-mapped region, a scraper regression against
    changed markup, and a missing or double-applied -60 shift. It is the most
    valuable guardrail in the file.
    """
    out = []
    for (mo, da) in sorted(set(new_days) & set(prev_days)):
        for i, name in enumerate(PRAYERS):
            delta = new_days[(mo, da)][i] - prev_days[(mo, da)][i]
            if abs(delta) > max_delta:
                out.append({"month": mo, "day": da, "prayer": name,
                            "delta": delta})
    return out


def format_violation(v, max_delta=10):
    return ("%02d-%02d %s moved %+d min from the previous year (limit %d)"
            % (v["month"], v["day"], v["prayer"], v["delta"], max_delta))


def check_cross_year(new_days, prev_days, max_delta=10):
    """String form of cross_year_violations, for callers wanting messages."""
    return [format_violation(v, max_delta)
            for v in cross_year_violations(new_days, prev_days, max_delta)]


def check_basis(raw_days, table_days, minutes=0):
    """Assert the published-to-device time basis, exactly.

    BELAL'S CANONICAL CIVIL-TIME BASIS IS JORDAN LOCAL TIME, UTC+3 - the same
    basis the Ministry publishes in, the same basis the DS3231 runs on, and the
    same basis the scheduler and Screen use. So the correct conversion from a
    published table to a device table is the IDENTITY, and `minutes` defaults
    to 0.

    This function used to be called check_shift() and defaulted to -60, because
    the original vendor firmware stored tables in UTC+2. Belal's clock is
    operated as Jordan local time, so that -60 made every prayer fire an hour
    early and put the published times an hour behind the Ministry on a public
    mosque display. See TIME-BASIS-DECISION.md.

    The guardrail is kept, not deleted: it is what makes a reintroduced -60 - or
    a stray +60, or any timezone conversion someone adds later - fail the build
    loudly instead of shipping silently. `minutes` stays a parameter precisely
    so a non-zero expectation must be stated deliberately.

    Also rejects any value whose shift crosses midnight. The device stores
    minutes past midnight and validates that a day is strictly ascending, so a
    wrapped value would silently produce an unusable table. Today the margin is
    large, but it is an invariant rather than a coincidence and is asserted as
    one.
    """
    errs = []
    missing = sorted(set(raw_days) - set(table_days))
    if missing:
        errs.append("device table is missing %d dates, first %02d-%02d"
                    % (len(missing), missing[0][0], missing[0][1]))

    for (mo, da) in sorted(set(raw_days) & set(table_days)):
        for i, name in enumerate(PRAYERS):
            unwrapped = raw_days[(mo, da)][i] + minutes
            if unwrapped < 0 or unwrapped >= 1440:
                errs.append(
                    "%02d-%02d %s crosses midnight when shifted by %+d min "
                    "(published %d min)"
                    % (mo, da, name, minutes, raw_days[(mo, da)][i]))
                return errs
            if table_days[(mo, da)][i] != unwrapped:
                errs.append(
                    "%02d-%02d %s is %d min, expected %d - the device table "
                    "differs from the published table by %+d min, but the "
                    "approved basis requires %+d (Jordan local UTC+3, no "
                    "conversion)"
                    % (mo, da, name, table_days[(mo, da)][i], unwrapped,
                       table_days[(mo, da)][i] - raw_days[(mo, da)][i],
                       minutes))
                return errs          # one example is enough to stop the build
    return errs


def load_ack(path):
    """Read an acknowledgement file admitting specific cross-year deviations.

    Shape:
        {"schema": 1, "year": 2027, "deviations": [
            {"region": "jordan.amman", "date": "2027-03-15", "prayer": "Isha",
             "delta_minutes": 14, "reason": "Ministry correction, circular 12"}
        ]}

    Every entry must name an exact delta. That requirement is the whole point:
    a blanket pre-approval cannot be written without already holding the real
    numbers, at which point the review the guardrail asked for has been done.
    """
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("schema") != ACK_SCHEMA:
        raise ValueError("acknowledgement schema is %r, expected %d"
                         % (doc.get("schema"), ACK_SCHEMA))
    entries = doc.get("deviations", [])
    for e in entries:
        for field in ("region", "date", "prayer", "delta_minutes", "reason"):
            if field not in e:
                raise ValueError("acknowledgement entry missing %r: %r"
                                 % (field, e))
        if not str(e["reason"]).strip():
            raise ValueError("acknowledgement entry has an empty reason: %r" % e)
    return doc


def ack_key(region, year, month, day, prayer):
    return "%s|%04d-%02d-%02d|%s" % (region, year, month, day, prayer)


def reconcile_ack(violations, ack_doc, region, year):
    """Match violations against acknowledgement entries.

    -> (errors, used_keys). A violation with no matching entry is an error. A
    delta that does not match within ACK_DELTA_TOLERANCE is an error. Unused
    entries are reported by the caller once every region has been processed,
    so a stale blanket file cannot quietly accumulate.
    """
    errs = []
    used = set()
    by_key = {}
    for e in (ack_doc or {}).get("deviations", []):
        by_key[ack_key(e["region"], year, *_parse_date(e["date"]),
                       prayer=e["prayer"])] = e

    for v in violations:
        key = ack_key(region, year, v["month"], v["day"], v["prayer"])
        entry = by_key.get(key)
        if entry is None:
            errs.append(format_violation(v))
            continue
        if abs(int(entry["delta_minutes"]) - v["delta"]) > ACK_DELTA_TOLERANCE:
            errs.append(
                "%s: acknowledgement expects %+d min but the data moved %+d min"
                % (key, int(entry["delta_minutes"]), v["delta"]))
            continue
        used.add(key)
    return errs, used


def all_ack_keys(ack_doc, year):
    keys = set()
    for e in (ack_doc or {}).get("deviations", []):
        keys.add(ack_key(e["region"], year, *_parse_date(e["date"]),
                         prayer=e["prayer"]))
    return keys


def _parse_date(text):
    _, mo, da = text.split("-")
    return int(mo), int(da)

"""Fetch official prayer times from the Jordanian Ministry of Awqaf.

    https://www.awqaf.gov.jo/ar/Pages/PrayerTime

The page is ASP.NET WebForms: a city dropdown, a from/to date range, and a
GridView that pages 10 rows at a time. There is no JSON API, so this drives the
form the way a browser does - POST the search, then walk the pager with
__doPostBack('ctl00$MainContent$gvWebparts', 'Page$N'), carrying __VIEWSTATE and
__EVENTVALIDATION forward on every request.

Times on the site are 12-hour with no AM/PM marker. Fajr and Shuruq are morning;
Dhuhr, Asr, Maghrib and Isha are afternoon/evening. Dhuhr is the awkward one - it
reads "12:40" before noon in summer, so it is resolved by continuity with Shuruq
rather than by a fixed rule.

Usage:
    python tools/fetch_awqaf.py --year 2027 --out ../awqaf_2027
    python tools/fetch_awqaf.py --year 2026 --city 1 --out /tmp/check

Be polite: this hits a government server. One run per year is plenty, and the
default delay between requests is deliberate.
"""
import argparse, os, re, ssl, sys, time
import http.cookiejar, urllib.parse, urllib.request

URL = "https://www.awqaf.gov.jo/ar/Pages/PrayerTime"
GRID = "ctl00$MainContent$gvWebparts"

# value -> (slug, arabic label). Value 1 is a real option that the page does not
# render in the dropdown; it is the default selection and covers the capital.
CITIES = {
    1:  ("amman-balqa-zarqa-madaba", "عمان، البلقاء، الزرقاء، مادبا"),
    2:  ("irbid",                    "اربد"),
    3:  ("karak",                    "الكرك"),
    4:  ("tafila",                   "الطفيلة"),
    5:  ("maan",                     "معان"),
    6:  ("aqaba",                    "العقبة"),
    7:  ("northern-aghwar",          "الأغوار الشمالية"),
    8:  ("jerash-ajloun",            "جرش وعجلون"),
    9:  ("mafraq",                   "المفرق"),
    11: ("dhiban",                   "ذيبان"),
    12: ("azraq",                    "الأزرق"),
    13: ("central-aghwar",           "الأغوار الوسطى"),
    14: ("shobak-petra",             "الشوبك والبتراء"),
    15: ("dhulail-hashimiya",        "الظليل والهاشمية"),
    19: ("ruwaished",                "الرويشد"),
    33: ("jerusalem",                "القدس"),
}

HIDDEN_RE = re.compile(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"')
ROW_RE    = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
CELL_RE   = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S)
GRID_RE   = re.compile(r'id="MainContent_gvWebparts".*?</table>', re.S)
TAG_RE    = re.compile(r"<[^>]+>")


def make_opener():
    # TLS verification stays on - the certificate chain is valid. The site
    # answers 451 to the default Python user-agent, which is why one is set.
    op = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = [("User-Agent", "Mozilla/5.0"), ("Referer", URL)]
    return op


def hidden_fields(html):
    return dict(HIDDEN_RE.findall(html))


def retry(fn, tries=4, base=2.0, what=""):
    """A government server drops connections. Retry with backoff rather than
    losing a 37-page walk to one timeout."""
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except Exception as e:
            if attempt == tries:
                raise
            wait = base * (2 ** (attempt - 1))
            sys.stderr.write("\n  %s failed (%s), retry %d/%d in %.0fs\n"
                             % (what or "request", type(e).__name__,
                                attempt, tries - 1, wait))
            time.sleep(wait)


def get(op, timeout=60):
    return retry(lambda: op.open(URL, timeout=timeout).read().decode("utf-8", "replace"),
                 what="GET")


def post(op, fields, timeout=90):
    def once():
        body = urllib.parse.urlencode(fields, encoding="utf-8").encode()
        req = urllib.request.Request(
            URL, body, {"Content-Type": "application/x-www-form-urlencoded"})
        return op.open(req, timeout=timeout).read().decode("utf-8", "replace")
    return retry(once, what="POST")


def parse_page(html):
    """-> [(dd/mm/yyyy, [six 'HH:MM' strings]), ...] for the rows on this page."""
    g = GRID_RE.search(html)
    if not g:
        return []
    out = []
    for tr in ROW_RE.findall(g.group()):
        cells = [TAG_RE.sub("", c).strip() for c in CELL_RE.findall(tr)]
        if len(cells) < 7:
            continue
        if not re.match(r"^\d{2}/\d{2}/\d{4}$", cells[0]):
            continue                          # header or pager row
        times = cells[1:7]
        if all(re.match(r"^\d{1,2}:\d{2}$", t) for t in times):
            out.append((cells[0], times))
    return out


def to_24h(times):
    """Site prints 12-hour with no meridiem. Resolve to minutes past midnight.

    Fajr and Shuruq are AM. The rest are PM, except that Dhuhr can legitimately
    fall before noon, so it is only pushed to PM when doing so keeps the day in
    ascending order.
    """
    def mins(t, pm):
        h, m = (int(x) for x in t.split(":"))
        if pm and h != 12:
            h += 12
        if not pm and h == 12:
            h = 0
        return h * 60 + m

    fajr   = mins(times[0], False)
    shuruq = mins(times[1], False)
    asr    = mins(times[3], True)
    maghrib= mins(times[4], True)
    isha   = mins(times[5], True)

    dhuhr_am, dhuhr_pm = mins(times[2], False), mins(times[2], True)
    dhuhr = dhuhr_pm if shuruq < dhuhr_pm < asr else dhuhr_am
    if not (shuruq < dhuhr < asr):
        dhuhr = dhuhr_am

    day = [fajr, shuruq, dhuhr, asr, maghrib, isha]
    if day != sorted(day) or len(set(day)) != 6:
        raise ValueError("cannot resolve AM/PM for %r -> %r" % (times, day))
    return day


def fetch_city(op, value, year, delay=1.0, verbose=True):
    """-> {(month, day): [six minute values]} for one region, whole year."""
    html = get(op)

    # The city and date inputs must be resubmitted on every request, including
    # the pager postbacks - drop them and the grid silently resets to page 1.
    base = {
        "ctl00$MainContent$DropCompany": str(value),
        "ctl00$MainContent$txtFromDate": "%d/01/01" % year,
        "ctl00$MainContent$txtToDate":   "%d/12/31" % year,
    }
    f = hidden_fields(html)
    f.update(base)
    f["ctl00$MainContent$btn_search"] = "ابحث"
    html = post(op, f)

    days, page = {}, 1
    while True:
        rows = parse_page(html)
        if not rows:
            break
        before = len(days)
        for date, times in rows:
            d, m, y = (int(x) for x in date.split("/"))
            if y == year:
                days[(m, d)] = to_24h(times)
        if verbose:
            sys.stderr.write("\r  page %-4d rows=%-5d" % (page, len(days)))
            sys.stderr.flush()
        if len(days) == before:
            break                              # pager looped, stop
        page += 1
        f = hidden_fields(html)
        f.update(base)
        f["__EVENTTARGET"]   = GRID
        f["__EVENTARGUMENT"] = "Page$%d" % page
        time.sleep(delay)
        html = post(op, f)
    if verbose:
        sys.stderr.write("\n")
    return days


def write_csv(path, year, days):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("date,Fajr,Shuruq,Dhuhr,Asr,Maghrib,Isha\n")
        for (m, d) in sorted(days):
            t = days[(m, d)]
            fh.write("%04d-%02d-%02d,%s\n" % (year, m, d,
                     ",".join("%02d:%02d" % (v // 60, v % 60) for v in t)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--out", default="awqaf")
    ap.add_argument("--city", type=int, action="append",
                    help="city value; repeatable. Default: all.")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--force", action="store_true",
                    help="re-fetch even if a complete CSV exists")
    args = ap.parse_args()

    wanted = args.city or sorted(CITIES)
    op = make_opener()
    expected = 366 if (args.year % 4 == 0 and
                       (args.year % 100 != 0 or args.year % 400 == 0)) else 365

    failed = []
    for value in wanted:
        slug, label = CITIES[value]
        path = os.path.join(args.out, "jordan.%s.csv" % slug)

        # Resume: a complete file from an earlier run is left alone, so one
        # dropped connection does not cost the whole set.
        if not args.force and os.path.exists(path):
            have = sum(1 for _ in open(path, encoding="utf-8")) - 1
            if have == expected:
                print("%-28s %3d/%d days  CACHED" % (slug, have, expected))
                continue

        sys.stderr.write("%s (%s)\n" % (slug, label))
        try:
            days = fetch_city(op, value, args.year, args.delay)
        except Exception as e:
            print("%-28s FAILED: %s: %s" % (slug, type(e).__name__, e))
            failed.append(slug)
            continue
        write_csv(path, args.year, days)
        flag = "OK" if len(days) == expected else "INCOMPLETE"
        if flag != "OK":
            failed.append(slug)
        print("%-28s %3d/%d days  %s  -> %s" % (slug, len(days), expected, flag, path))

    if failed:
        print("\nincomplete: %s\nre-run the same command to retry just these."
              % ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

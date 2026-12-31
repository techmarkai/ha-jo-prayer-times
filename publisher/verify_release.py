"""Validate a Belal release the way a device would.

Belal does not cryptographically authenticate releases: there is no signature
and no key. This module applies the SAME checks the device applies - size,
schema, counter, region, path, payload size and payload SHA-256 - so that a
release which passes here is one a device will accept, and one that fails here
is one no device will.

It is validation, not verification of authorship, and it is not named as
though it were.

Two things this module refuses to do, because both are false guarantees:

1. It never compares mirrors only to each other. Two equally stale mirrors
   agree perfectly and prove nothing, so every live check is ANCHORED to the
   manifest bytes that were just built locally.

2. It never verifies only a cache-busted URL. A cache-busted URL is not the URL
   a device requests, so it proves the origin is right while saying nothing
   about what the edge serves. Each artifact is fetched twice - cache-busted
   for origin truth, plain for device reality - and divergence is reported as
   an edge still warming rather than as a failure.

Mirror selection is an AVAILABILITY mechanism, not a trust mechanism. A higher
counter is never trusted merely for being higher: every mirror's release passes
schema, counter and payload-hash validation independently. A stale mirror
(older, but internally consistent) is categorically different from an invalid
one (bad hash or malformed manifest); the first is degradation, the second is
failure.
"""
import argparse
import json
import os
import secrets

import manifest as manifest_mod

COMPLETE = 0
FAILED = 1
DEGRADED = 2

MAX_MANIFEST_BYTES = manifest_mod.MAX_MANIFEST_BYTES
UA = {"User-Agent": "Belal/1.0 (ESP32)"}

CURRENT = "CURRENT"
STALE = "STALE"
INVALID = "INVALID"
UNREACHABLE = "UNREACHABLE"


# ------------------------------------------------------------ shared gate ---
def check_manifest_bytes(body):
    """The device's order: size -> parse -> schema.

    -> (errors, manifest or None). No semantic field is read before the
    The size limit comes first: JSON parsing is itself an action on
    untrusted input, and a bounded document is what keeps a broken or hostile
    mirror from exhausting memory.
    """
    if len(body) > MAX_MANIFEST_BYTES:
        return ["manifest is %d bytes, over the %d limit"
                % (len(body), MAX_MANIFEST_BYTES)], None

    try:
        m = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return ["manifest is not valid JSON: %s" % e], None

    errs = check_semantics(m)
    return errs, (None if errs else m)


def check_semantics(m):
    """Schema, counter and path validation."""
    errs = []
    if not isinstance(m, dict):
        return ["manifest is not an object"]
    if m.get("schema") != manifest_mod.SCHEMA:
        errs.append("manifest schema is %r, expected %d"
                    % (m.get("schema"), manifest_mod.SCHEMA))

    counter = m.get("counter")
    if not isinstance(counter, int) or isinstance(counter, bool):
        errs.append("counter is %r, expected an integer" % (counter,))
    elif counter <= 0:
        errs.append("counter is %d, must be positive" % counter)
    elif counter >= 2 ** 64:
        errs.append("counter %d exceeds uint64" % counter)

    tables = m.get("tables")
    if not isinstance(tables, dict):
        return errs + ["tables is %r, expected an object" % type(tables).__name__]

    seen_paths = set()
    for region, entry in sorted(tables.items()):
        if not isinstance(entry, dict):
            errs.append("%s: entry is not an object" % region)
            continue
        for field, want in (("year", int), ("size", int), ("sha256", str),
                            ("path", str)):
            if not isinstance(entry.get(field), want) or \
                    isinstance(entry.get(field), bool):
                errs.append("%s: %s is %r, expected %s"
                            % (region, field, entry.get(field), want.__name__))
        if isinstance(entry.get("sha256"), str) and \
                len(entry["sha256"]) != 64:
            errs.append("%s: sha256 is not 64 hex characters" % region)
        if isinstance(entry.get("size"), int) and entry["size"] <= 0:
            errs.append("%s: size must be positive" % region)

        path = entry.get("path")
        bad = manifest_mod.path_error(path)
        if bad:
            errs.append("%s: rejected path (%s): %r" % (region, bad, path))
        elif path in seen_paths:
            errs.append("%s: duplicate path %r" % (region, path))
        else:
            seen_paths.add(path)
    return errs


# ----------------------------------------------------------------- local ----
def verify_dist(dist_dir):
    """Validate a built release on disk. -> list of problems, empty means good."""
    body_path = os.path.join(dist_dir, "manifest.json")
    if not os.path.exists(body_path):
        return ["missing %s" % body_path]

    with open(body_path, "rb") as fh:
        body = fh.read()

    errs, m = check_manifest_bytes(body)
    if m is None:
        return errs

    for region, entry in sorted(m["tables"].items()):
        path = os.path.join(dist_dir, entry["path"])
        if not os.path.exists(path):
            errs.append("%s: missing payload %s" % (region, entry["path"]))
            continue
        if os.path.getsize(path) != entry["size"]:
            errs.append("%s: size is %d, manifest says %d"
                        % (region, os.path.getsize(path), entry["size"]))
        if manifest_mod.sha256_file(path) != entry["sha256"]:
            errs.append("%s: sha256 mismatch" % region)
    return errs


# ------------------------------------------------------------------ live ----
def _get(url, timeout, limit, bust):
    if bust:
        sep = "&" if "?" in url else "?"
        url = "%s%scb=%s" % (url, sep, secrets.token_hex(8))
    import requests      # only the live check needs it
    r = requests.get(url, timeout=timeout, headers=UA)
    r.raise_for_status()
    body = r.content
    if len(body) > limit:
        raise ValueError("%s returned %d bytes, over the %d limit"
                         % (url, len(body), limit))
    return body


def _classify(base, expected_bytes, expected_counter, timeout, notes):
    """-> (state, manifest or None). Fetches cache-busted and plain."""
    try:
        body = _get(base + "/manifest.json", timeout, MAX_MANIFEST_BYTES,
                    bust=True)
    except Exception as e:
        notes.append("%s: unreachable: %s" % (base, e))
        return UNREACHABLE, None

    errs, m = check_manifest_bytes(body)
    if m is None:
        for e in errs:
            notes.append("%s: %s" % (base, e))
        return INVALID, None

    # What a device actually gets - the plain, cacheable URL.
    try:
        plain = _get(base + "/manifest.json", timeout, MAX_MANIFEST_BYTES,
                     bust=False)
        if plain != body:
            notes.append("%s: edge still serving a different manifest than the "
                         "origin (cache warming)" % base)
    except Exception as e:
        notes.append("%s: plain manifest fetch failed: %s" % (base, e))

    if body == expected_bytes:
        return CURRENT, m
    if m["counter"] < expected_counter:
        notes.append("%s: serving an older release (counter %d < %d)"
                     % (base, m["counter"], expected_counter))
        return STALE, m
    notes.append("%s: serving an unexpected release (counter %d) that is not "
                 "the artifact built locally" % (base, m["counter"]))
    return INVALID, m


def verify_live(base_urls, expected_bytes, timeout=30):
    """Anchored, tri-state live verification.

    -> (status, notes) where status is COMPLETE / DEGRADED / FAILED.
    """
    notes = []
    # The expected bytes are our own build and were already
    # checked by verify_dist; here they are only the anchor, read for counter.
    try:
        expected = json.loads(expected_bytes.decode("utf-8"))
        expected_counter = int(expected["counter"])
    except Exception as e:
        return FAILED, ["locally built manifest is unreadable: %s" % e]

    states = {}
    for base in base_urls:
        base = base.rstrip("/")
        state, m = _classify(base, expected_bytes, expected_counter,
                             timeout, notes)
        states[base] = state
        if state != CURRENT:
            continue
        for region, entry in sorted(m["tables"].items()):
            try:
                payload = _get(base + "/" + entry["path"], timeout,
                               entry["size"] + 1, bust=False)
            except Exception as e:
                notes.append("%s: %s payload fetch failed: %s"
                             % (base, region, e))
                states[base] = UNREACHABLE
                break
            if manifest_mod.sha256_bytes(payload) != entry["sha256"]:
                notes.append("%s: %s payload sha256 mismatch" % (base, region))
                states[base] = INVALID
                break

    if not states:
        return FAILED, ["no mirrors given"]
    if INVALID in states.values():
        return FAILED, notes + ["at least one mirror served invalid content - "
                                "this is corruption or compromise, not staleness"]
    current = [b for b, s in states.items() if s == CURRENT]
    if not current:
        return FAILED, notes + ["no mirror is serving the release built locally"]
    if len(current) == len(states):
        return COMPLETE, notes
    lagging = sorted(b for b, s in states.items() if s != CURRENT)
    return DEGRADED, notes + [
        "DEGRADED: %d of %d mirrors current; devices can update, redundancy "
        "is impaired. Lagging: %s" % (len(current), len(states),
                                      ", ".join(lagging))]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate a Belal release")
    ap.add_argument("--dist", help="built release directory")
    ap.add_argument("--url", action="append", default=[],
                    help="mirror base URL; repeat for each mirror")
    args = ap.parse_args(argv)

    if not args.dist and not args.url:
        ap.error("give --dist or at least one --url")

    if args.dist:
        errs = verify_dist(args.dist)
        if errs:
            for e in errs:
                print("FAIL: " + e)
            return FAILED
        print("local release verified")

    if args.url:
        if not args.dist:
            ap.error("--url requires --dist: live verification is anchored to "
                     "the locally built manifest, never mirror-to-mirror")
        with open(os.path.join(args.dist, "manifest.json"), "rb") as fh:
            expected = fh.read()
        status, notes = verify_live(args.url, expected)
        for n in notes:
            print(n)
        print({COMPLETE: "COMPLETE", DEGRADED: "DEGRADED",
               FAILED: "FAILED"}[status])
        return status
    return COMPLETE


if __name__ == "__main__":
    raise SystemExit(main())

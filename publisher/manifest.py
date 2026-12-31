"""Manifest construction and release counter derivation.

The manifest is the only signed object. It carries a SHA-256 for every payload,
so the manifest transitively describes the whole release: every payload is
named by its own SHA-256, and the path repeats that digest.

COUNTER MODEL - read this before changing anything here.

Guaranteed and enforced:
  * the durable local floor never decreases
  * a published counter updates the floor
  * counter is uint64; gaps are harmless

Operational assumption, NOT guaranteed:
  * Belal has a single supported publisher and publications are infrequent.
    next_counter() is a read-then-write against static hosting, which has no
    compare-and-swap, so concurrent publication can mint the same counter.
    That is outside the supported operating model. It is an operational
    failure, not a safety failure - both releases are validly signed and no
    device installs incorrect data. Recovery is to publish a strictly higher
    counter. No lock service or database is introduced, because a single
    publisher does not need one.
"""
import hashlib
import json
import os

SCHEMA = 1
MAX_MANIFEST_BYTES = 8192
PATH_HASH_CHARS = 64          # full SHA-256, frozen in design revision 2 R8


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(blob):
    return hashlib.sha256(blob).hexdigest()


# --------------------------------------------------------------- counter ----
def read_floor(state_path):
    if not os.path.exists(state_path):
        return 0
    with open(state_path, encoding="utf-8") as fh:
        return int(json.load(fh).get("counter", 0))


def write_floor(state_path, value):
    """Raise the durable floor. Never lowers it."""
    current = read_floor(state_path)
    new = max(current, int(value))
    directory = os.path.dirname(state_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(state_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"counter": new}, fh, indent=2)
        fh.write("\n")
    return new


# The device gate is `candidate > max(installed_counter, MIN_COUNTER)` with
# MIN_COUNTER == 1, so the floor is EXCLUSIVE and the smallest counter a
# device will ever install is 2. Counter 1 is expressible and permanently
# uninstallable.
#
# GATE N found this the hard way: the first release this publisher emitted
# carried counter 1, and a freshly erased device rejected it as "not newer"
# while every network layer worked perfectly. Left unfixed it would have
# broken the first real deployment, and only the first, which is the worst
# kind of bug to find late.
FIRST_INSTALLABLE_COUNTER = 2


def next_counter(live_counters, local_floor):
    """max(highest known live counter, durable local floor) + 1, never below
    the smallest counter a device can actually install.

    The local floor is a floor, not an authority: a live mirror that is ahead
    wins, which is what makes a stale checkout harmless. An unreachable mirror
    cannot drag the counter backwards, because the floor holds the last value
    this machine published.
    """
    highest = max([int(c) for c in live_counters] + [int(local_floor), 0])
    return max(highest + 1, FIRST_INSTALLABLE_COUNTER)


# -------------------------------------------------------------- manifest ----
def content_path(year, region, sha256hex):
    """Content-addressed payload location.

    The digest in the filename means a republished payload occupies a URL that
    has never been fetched, so no cache can hold stale bytes for it, and old
    payloads stay live at their own URLs for rollback. It also makes path
    opacity structurally enforced: a device cannot derive this name from
    (year, region), so it cannot take the shortcut of constructing one.
    """
    return "tables/%d/%s.%s.btrp" % (year, region, sha256hex[:PATH_HASH_CHARS])


def table_entry(path, year, rel_path):
    return {
        "year": year,
        "size": os.path.getsize(path),
        "sha256": sha256_file(path),
        "path": rel_path,
    }


def build_manifest(counter, published, tables, firmware=None):
    m = {
        "schema": SCHEMA,
        "counter": counter,
        "published": published,
        "tables": tables,
    }
    if firmware is not None:
        m["firmware"] = firmware
    return m


def manifest_bytes(m):
    """Deterministic serialisation, size-checked.

    The device parses these exact bytes, so nothing here
    may vary between builds of the same manifest. Sorted keys and a fixed
    indent give byte-identical output, which also lets publication compare a
    mirror against the artifact that was built locally.
    """
    text = json.dumps(m, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    raw = text.encode("utf-8")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError(
            "manifest is %d bytes, over the %d limit the device enforces"
            % (len(raw), MAX_MANIFEST_BYTES))
    return raw


# ---------------------------------------------------------------- paths -----
def path_error(rel_path):
    """-> reason string if this payload path must be rejected, else None.

    Mirrors the device's path gate. Paths are opaque strings taken from the
    verified manifest; these are the rules that keep an opaque string from
    escaping the payload tree if the manifest is ever wrong or hostile.
    """
    if not isinstance(rel_path, str) or not rel_path:
        return "path is not a non-empty string"
    if rel_path.startswith("/") or rel_path.startswith("\\"):
        return "path is absolute"
    if len(rel_path) > 1 and rel_path[1] == ":":
        return "path is absolute (drive letter)"
    if "://" in rel_path:
        return "path carries a URL scheme"
    parts = rel_path.replace("\\", "/").split("/")
    if ".." in parts:
        return "path contains .."
    if parts[0] != "tables":
        return "path resolves outside tables/"
    return None

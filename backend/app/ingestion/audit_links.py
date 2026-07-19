"""
Link & endpoint auditor.

Runs a real HTTP reachability check against every configured ingestion source
(sanctions bulk lists, criminal APIs, and a sample of regulator domains) and
prints a status report. Use this to verify links are functional and spot
deprecated endpoints — this is the live check the design doc calls for, and it
must be run from an environment with outbound network access.

    python3 -m app.ingestion.audit_links            # all sources
    python3 -m app.ingestion.audit_links --sanctions

Returns a non-zero exit code if any source is unreachable, so it can gate CI.
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .sources import CRIMINAL_SOURCES, REGULATOR_DOMAINS, SANCTIONS_SOURCES

TIMEOUT = 20


def check(url: str, method: str = "HEAD") -> tuple[int | str, str]:
    """Return (status_code_or_error, note). Falls back to a ranged GET when the
    server rejects HEAD (many gov endpoints do)."""
    req = urllib.request.Request(url, method=method, headers={
        "User-Agent": "Kilalanin-Screening/1.0 (link-audit)",
        "Range": "bytes=0-0",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310
            return resp.status, resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        if method == "HEAD" and e.code in (403, 405, 501):
            return check(url, method="GET")
        return e.code, e.reason
    except Exception as e:  # noqa: BLE001
        return "ERR", str(e)[:80]


def _emit(label: str, url: str) -> bool:
    status, note = check(url)
    ok = isinstance(status, int) and 200 <= status < 400
    flag = "OK " if ok else "FAIL"
    print(f"  [{flag}] {status:<4} {label:<38} {url}")
    if note and not ok:
        print(f"         ↳ {note}")
    return ok


def main(argv: list[str]) -> int:
    only_sanctions = "--sanctions" in argv
    failures = 0

    print("\n=== SANCTIONS bulk sources ===")
    for s in SANCTIONS_SOURCES:
        if not _emit(s.name, s.url):
            failures += 1

    if not only_sanctions:
        print("\n=== CRIMINAL connectors ===")
        for s in CRIMINAL_SOURCES:
            if not _emit(s.name, s.url):
                failures += 1

        print("\n=== REGULATORY domains (sample of first 12) ===")
        sample = REGULATOR_DOMAINS[:12]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda d: (d, check("https://" + d)), sample))
        for domain, (status, note) in results:
            ok = isinstance(status, int) and 200 <= status < 400
            print(f"  [{'OK ' if ok else 'FAIL'}] {status:<4} https://{domain}")
            if not ok:
                failures += 1

    print(f"\n{'ALL REACHABLE' if not failures else str(failures) + ' UNREACHABLE'}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

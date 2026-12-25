"""Whether MusicDatabaseWired's pinned packages (wired/requirements.txt) have known
vulnerabilities, asked of OSV (osv.dev, which also has GitHub's and PyPI's advisories).
Sends only the packages' names and versions; changes nothing. Exit code: 0 none, 1 some,
2 couldn't ask.

    python3 tools/audit_wired_packages.py
"""

import json
import sys
import urllib.request
from pathlib import Path

REQUIREMENTS = Path(__file__).resolve().parents[1] / "wired/requirements.txt"
OSV = "https://api.osv.dev/v1/"


def _ask(path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(OSV + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


def main() -> int:
    lines = REQUIREMENTS.read_text().splitlines()
    packages = [tuple(line.strip().split("==")) for line in lines if line.strip() and not line.startswith("#")]
    try:
        queries = [{"package": {"name": name, "ecosystem": "PyPI"}, "version": version} for name, version in packages]
        results = _ask("querybatch", {"queries": queries})["results"]
        found = 0
        for (name, version), result in zip(packages, results, strict=True):
            for vulnerability in result.get("vulns", []):
                found += 1
                details = _ask(f"vulns/{vulnerability['id']}")
                fixed = sorted({event["fixed"] for affected in details.get("affected", [])
                                for ranges in affected.get("ranges", []) if ranges.get("type") == "ECOSYSTEM"
                                for event in ranges["events"] if "fixed" in event})
                print(f"{name} {version}: {vulnerability['id']} {details.get('summary', '')} "
                      f"(fixed in {', '.join(fixed) or '?'})")
    except (OSError, ValueError, KeyError) as exc:
        print(f"Couldn't ask OSV: {exc}", file=sys.stderr)
        return 2
    print(f"{len(packages)} packages checked, {found} known vulnerabilities.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

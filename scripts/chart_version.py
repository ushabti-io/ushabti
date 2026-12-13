"""Print the Helm chart version for a package version, or check Chart.yaml.

The packages use PEP 440 versions, such as 0.1.0.dev2. A Helm chart version
must be SemVer 2, so the same release is written 0.1.0-dev.2 there. The chart's
appVersion keeps the package version as it is, because it names the image tag.

    python scripts/chart_version.py 0.1.0.dev2        prints 0.1.0-dev.2
    python scripts/chart_version.py --check 0.1.0.dev2
        exits 1 unless Chart.yaml has version 0.1.0-dev.2 and appVersion 0.1.0.dev2
"""

import re
import sys
from pathlib import Path

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "ushabti" / "Chart.yaml"

PEP440 = re.compile(r"^(?P<release>\d+\.\d+\.\d+)(?:\.dev(?P<dev>\d+))?$")
"""The version forms this project releases: X.Y.Z and X.Y.Z.devN.

Alpha, beta, and release candidate versions are refused on purpose. Their
PEP 440 order cannot be kept by a plain SemVer spelling: 1.2.3.dev2 comes
before 1.2.3a1, but 1.2.3-dev.2 sorts after 1.2.3-alpha.1, and a chart
version that goes backwards is one Helm and Flux may never pick up. Add an
order-preserving spelling, with tests for the order, before releasing one.
"""


def chart_version(version: str) -> str:
    """The SemVer 2 chart version for a package version: X.Y.Z.devN becomes X.Y.Z-dev.N."""
    match = PEP440.match(version)
    if match is None:
        raise ValueError(f"{version!r} is not a version this script knows: use X.Y.Z or X.Y.Z.devN")
    release = match["release"]
    return f"{release}-dev.{match['dev']}" if match["dev"] else release


def chart_fields(text: str) -> dict[str, str]:
    """The top-level version and appVersion of a Chart.yaml."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key in ("version", "appVersion"):
            fields[key] = value.strip().strip("\"'")
    return fields


def check(version: str, text: str) -> list[str]:
    """What is wrong with a Chart.yaml for a package version. Empty when nothing is."""
    fields = chart_fields(text)
    problems = []
    if fields.get("appVersion") != version:
        problems.append(f"appVersion is {fields.get('appVersion')!r}, expected {version!r}")
    expected = chart_version(version)
    if fields.get("version") != expected:
        problems.append(f"version is {fields.get('version')!r}, expected {expected!r}")
    return problems


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"] and len(argv) == 2:
        problems = check(argv[1], CHART.read_text(encoding="utf-8"))
        for problem in problems:
            sys.stderr.write(f"{CHART.name}: {problem}\n")
        return 1 if problems else 0
    if len(argv) == 1:
        sys.stdout.write(chart_version(argv[0]) + "\n")
        return 0
    sys.stderr.write("usage: chart_version.py [--check] VERSION\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

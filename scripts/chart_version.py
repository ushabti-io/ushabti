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

PEP440 = re.compile(
    r"^(?P<release>\d+\.\d+\.\d+)"
    r"(?:(?P<pre>a|b|rc)(?P<pre_n>\d+))?"
    r"(?:\.dev(?P<dev>\d+))?$"
)
PRE_NAMES = {"a": "alpha", "b": "beta", "rc": "rc"}


def chart_version(version: str) -> str:
    """The SemVer 2 chart version for a PEP 440 package version."""
    match = PEP440.match(version)
    if match is None:
        raise ValueError(
            f"{version!r} is not a version this script knows: "
            "use X.Y.Z with an optional aN, bN, or rcN and an optional .devN"
        )
    parts: list[str] = []
    if match["pre"]:
        parts += [PRE_NAMES[match["pre"]], match["pre_n"]]
    if match["dev"]:
        parts += ["dev", match["dev"]]
    release = match["release"]
    return f"{release}-{'.'.join(parts)}" if parts else release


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

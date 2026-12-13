"""The Helm chart version moves with every release, in SemVer form."""

import importlib.util
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "chart_version.py"
CHART = REPO / "deploy" / "helm" / "ushabti" / "Chart.yaml"

pytestmark = pytest.mark.skipif(not CHART.exists(), reason="the Helm chart is not present")


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("chart_version", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script() -> ModuleType:
    return load_script()


def package_version() -> str:
    text = (REPO / "packages" / "ushabti" / "pyproject.toml").read_text(encoding="utf-8")
    version: str = tomllib.loads(text)["project"]["version"]
    return version


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0", "0.1.0"),
        ("0.1.0.dev2", "0.1.0-dev.2"),
        ("1.2.3a1", "1.2.3-alpha.1"),
        ("1.2.3b4", "1.2.3-beta.4"),
        ("1.2.3rc2", "1.2.3-rc.2"),
        ("1.2.3rc2.dev1", "1.2.3-rc.2.dev.1"),
    ],
)
def test_a_package_version_becomes_a_semver_chart_version(
    script: ModuleType, version: str, expected: str
) -> None:
    assert script.chart_version(version) == expected


@pytest.mark.parametrize("version", ["0.1", "v0.1.0", "0.1.0.post1", "0.1.0-dev.2", ""])
def test_an_unknown_version_form_is_refused(script: ModuleType, version: str) -> None:
    with pytest.raises(ValueError, match="not a version"):
        script.chart_version(version)


def test_the_chart_carries_the_package_version(script: ModuleType) -> None:
    problems = script.check(package_version(), CHART.read_text(encoding="utf-8"))
    assert problems == [], (
        "set version and appVersion in deploy/helm/ushabti/Chart.yaml; "
        "scripts/chart_version.py prints the chart version"
    )


def test_the_check_names_each_field_that_is_wrong(script: ModuleType) -> None:
    text = 'version: 0.1.0\nappVersion: "0.1.0.dev1"\n'
    problems = script.check("0.1.0.dev2", text)
    assert len(problems) == 2
    assert problems[0].startswith("appVersion")
    assert problems[1].startswith("version")


def test_the_release_workflow_checks_the_chart_against_the_tag() -> None:
    release = (REPO / ".github" / "workflows" / "release.yaml").read_text(encoding="utf-8")
    assert "scripts/chart_version.py --check" in release

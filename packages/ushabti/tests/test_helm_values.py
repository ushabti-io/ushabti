"""The chart ships no spell, and every spell its test values bring is safe."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from ushabti.spell import parse_spell

REPO = Path(__file__).resolve().parents[3]
CHART = REPO / "deploy" / "helm" / "ushabti"
CI_VALUES = sorted((CHART / "ci").glob("*.yaml"))

pytestmark = pytest.mark.skipif(not CHART.exists(), reason="the Helm chart is not present")


def values(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def test_the_default_values_ship_no_spell_and_no_ushabti() -> None:
    defaults = values(CHART / "values.yaml")
    assert defaults["spells"] == {}
    assert defaults["ushabti"] == []


def test_the_chart_refuses_to_render_without_a_spell() -> None:
    helpers = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    assert "no spell is given" in helpers
    assert "no ushabti is listed" in helpers


def test_there_are_test_values_to_check() -> None:
    assert len(CI_VALUES) >= 5


@pytest.mark.parametrize("path", CI_VALUES, ids=lambda path: path.name)
def test_every_test_values_file_brings_the_spells_its_ushabti_run(path: Path) -> None:
    given = values(path)
    spells = given.get("spells") or {}
    assert spells, f"{path.name} has no spell, and the chart ships none"
    for entry in given.get("ushabti") or []:
        assert entry["spell"] in spells, f"{entry['name']} runs a spell {path.name} does not give"


@pytest.mark.parametrize("path", CI_VALUES, ids=lambda path: path.name)
def test_every_spell_in_the_test_values_is_valid_and_dry_run(path: Path) -> None:
    for name, data in (values(path).get("spells") or {}).items():
        spell = parse_spell(yaml.safe_dump(data), source=f"{path.name}: {name}")
        assert spell.name == name
        assert spell.spec.weighing.dry_run is True
        assert data["spec"]["weighing"]["dry_run"] is True, "say dry_run: true out loud"

"""The chart ships no spell, and every spell its test values bring is safe."""

import json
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


def test_a_secret_env_entry_can_be_optional_and_the_admin_token_cannot() -> None:
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    entry = schema["properties"]["agent"]["properties"]["secretEnv"]["items"]
    assert entry["properties"]["optional"] == {"type": "boolean"}
    assert "optional" not in entry["required"]

    deployment = (CHART / "templates" / "agent-deployment.yaml").read_text(encoding="utf-8")
    assert "{{- if .optional }}" in deployment
    helpers = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    admin_token = helpers.split('define "ushabti.adminTokenEnv"')[1].split(
        "{{- end }}\n{{- end }}"
    )[0]
    assert "optional" not in admin_token


def test_the_test_values_render_an_optional_secret_reference() -> None:
    entries = [
        entry
        for path in CI_VALUES
        for entry in (values(path).get("agent") or {}).get("secretEnv") or []
    ]
    assert any(entry.get("optional") is True for entry in entries)
    assert any(not entry.get("optional", False) for entry in entries)


def test_write_verbs_never_render_without_the_admission_policy() -> None:
    rbac = (CHART / "templates" / "rbac.yaml").read_text(encoding="utf-8")
    policy = (CHART / "templates" / "admission-policy.yaml").read_text(encoding="utf-8")
    assert "{{- if .Values.agent.rbac.allowWrite }}" in rbac
    first_line = policy.splitlines()[0]
    assert first_line == "{{- if and .Values.agent.rbac.create .Values.agent.rbac.allowWrite }}"
    assert "rbac.create" in rbac.splitlines()[0]
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    rbac_keys = schema["properties"]["agent"]["properties"]["rbac"]["properties"]
    assert not any("admission" in key.lower() for key in rbac_keys), "the policy has no off switch"


def test_the_admission_policy_allows_only_the_restart_annotation_and_fails_closed() -> None:
    policy = (CHART / "templates" / "admission-policy.yaml").read_text(encoding="utf-8")
    assert "'kubectl.kubernetes.io/restartedAt'" in policy
    assert policy.count("failurePolicy: Fail") == 2
    assert policy.count("validationActions: [Deny]") == 2
    assert 'resources: ["deployments"]' in policy
    assert 'resources: ["deployments/scale"]' in policy
    assert policy.count("request.userInfo.username == {{ $user | quote }}") == 2


def test_the_default_scale_bounds_forbid_scaling_to_zero() -> None:
    scale = values(CHART / "values.yaml")["agent"]["rbac"]["scale"]
    assert scale == {"minReplicas": 1, "maxReplicas": 10}

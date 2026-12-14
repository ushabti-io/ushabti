"""The Proxmox implements, answered by a fake proxmoxer client."""

import sys
from typing import Any

import pytest
import yaml
from pydantic import JsonValue, ValidationError

from sdk_testkit import spell_data, weighed
from ushabti import Field, FieldKind, ImplementKind, MissingExtraError, Verdict, default_registry
from ushabti.errors import ImplementError, SpellError, UnweighedWriteError
from ushabti.implements import Implement
from ushabti.implements.proxmox import (
    ListVms,
    NodeStatus,
    StartVm,
    _open,
    credentials_for,
    implements,
)
from ushabti.maat import Comparison, Condition
from ushabti.spell import parse_spell

proxmoxer = pytest.importorskip("proxmoxer")
requests = pytest.importorskip("requests")

from proxmoxer.core import ResourceException  # type: ignore[import-untyped]  # noqa: E402

SECRET = "0b1c2d3e-test-secret"
HOMELAB = Field(
    name="homelab-proxmox",
    kind=FieldKind.PROXMOX,
    nodes=("pve-a", "pve-b"),
    vmids=(101, 102),
    endpoint="${TEST_PVE_URL}",
    token_id="${TEST_PVE_TOKEN_ID}",
    token_secret="${TEST_PVE_TOKEN_SECRET}",
)


@pytest.fixture(autouse=True)
def proxmox_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_PVE_URL", "https://pve.example.invalid:8006")
    monkeypatch.setenv("TEST_PVE_TOKEN_ID", "ushabti@pve!vigil")
    monkeypatch.setenv("TEST_PVE_TOKEN_SECRET", SECRET)


class FakeApi:
    """Answers like proxmoxer's ProxmoxAPI and remembers every request.

    ``answers`` maps (method, path) to a value to return or an exception to raise.
    """

    def __init__(self, answers: dict[tuple[str, str], Any] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.opened: list[str] = []

    def connect(self, field: Field) -> "FakeResource":
        self.opened.append(field.name)
        return FakeResource(self, "")


class FakeResource:
    def __init__(self, api: FakeApi, path: str) -> None:
        self._api = api
        self._path = path

    def __getattr__(self, item: str) -> "FakeResource":
        return FakeResource(self._api, f"{self._path}/{item}")

    def __call__(self, resource_id: object) -> "FakeResource":
        return FakeResource(self._api, f"{self._path}/{resource_id}")

    def _request(self, method: str, options: dict[str, Any]) -> Any:
        self._api.calls.append((method, self._path, options))
        answer = self._api.answers.get((method, self._path))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get(self, **params: Any) -> Any:
        return self._request("GET", params)

    def post(self, **data: Any) -> Any:
        return self._request("POST", data)


GIB = 1024**3

NODES = [
    {"node": "pve-a", "status": "online", "cpu": 0.05},
    {"node": "pve-b", "status": "offline"},
]
STATUS = {
    "uptime": 86400,
    "cpu": 0.125,
    "cpuinfo": {"cpus": 8, "model": "test cpu"},
    "loadavg": ["0.50", "0.40", "0.30"],
    "memory": {"total": 32 * GIB, "used": 24 * GIB, "free": 8 * GIB},
    "swap": {"total": 0, "used": 0, "free": 0},
    "rootfs": {"total": 100 * GIB, "used": 25 * GIB, "avail": 75 * GIB},
    "pveversion": "pve-manager/9.1.1/0123456789abcdef",
}
STORAGE = [
    {"storage": "local", "type": "dir", "active": 1, "total": 100 * GIB, "used": 25 * GIB},
    {
        "storage": "local-lvm",
        "type": "lvmthin",
        "active": 1,
        "shared": 0,
        "total": 400 * GIB,
        "used": 340 * GIB,
    },
    {"storage": "nas", "type": "nfs", "active": 0, "shared": 1},
]
VMS = [
    {"vmid": 102, "name": "k3s-agent-1", "status": "stopped", "cpus": 4, "maxmem": 8 * GIB},
    {
        "vmid": 101,
        "name": "k3s-server-1",
        "status": "running",
        "uptime": 3600,
        "cpu": 0.2,
        "cpus": 4,
        "mem": 4 * GIB,
        "maxmem": 8 * GIB,
        "tags": "k3s;server",
    },
    {"vmid": 9000, "name": "ubuntu-template", "status": "stopped", "template": 1},
]


def obj(value: JsonValue) -> dict[str, JsonValue]:
    assert isinstance(value, dict)
    return value


def answers(**extra: Any) -> dict[tuple[str, str], Any]:
    base: dict[tuple[str, str], Any] = {
        ("GET", "/nodes"): NODES,
        ("GET", "/nodes/pve-a/status"): STATUS,
        ("GET", "/nodes/pve-a/storage"): STORAGE,
        ("GET", "/nodes/pve-a/qemu"): VMS,
    }
    for key, value in extra.items():
        method, path = key.split(" ", 1)
        base[(method, path)] = value
    return base


# Reading a node


async def test_node_status_shapes_an_online_node() -> None:
    api = FakeApi(answers())
    result = obj(await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB))
    assert result == {
        "node": "pve-a",
        "online": True,
        "status": "online",
        "uptime_seconds": 86400,
        "cpu_percent": 12.5,
        "cpus": 8,
        "load_average": [0.5, 0.4, 0.3],
        "memory": {"total_bytes": 32 * GIB, "used_bytes": 24 * GIB, "used_percent": 75.0},
        "swap": {"total_bytes": 0, "used_bytes": 0, "used_percent": None},
        "rootfs": {"total_bytes": 100 * GIB, "used_bytes": 25 * GIB, "used_percent": 25.0},
        "memory_used_percent": 75.0,
        "rootfs_used_percent": 25.0,
        "storage_max_used_percent": 85.0,
        "storage": [
            {
                "name": "local",
                "type": "dir",
                "active": True,
                "shared": False,
                "total_bytes": 100 * GIB,
                "used_bytes": 25 * GIB,
                "used_percent": 25.0,
            },
            {
                "name": "local-lvm",
                "type": "lvmthin",
                "active": True,
                "shared": False,
                "total_bytes": 400 * GIB,
                "used_bytes": 340 * GIB,
                "used_percent": 85.0,
            },
            {
                "name": "nas",
                "type": "nfs",
                "active": False,
                "shared": True,
                "total_bytes": None,
                "used_bytes": None,
                "used_percent": None,
            },
        ],
        "pve_version": "pve-manager/9.1.1/0123456789abcdef",
    }
    assert api.calls == [
        ("GET", "/nodes", {}),
        ("GET", "/nodes/pve-a/status", {}),
        ("GET", "/nodes/pve-a/storage", {"enabled": 1}),
    ]


async def test_an_offline_node_is_reported_from_the_cluster_list_alone() -> None:
    api = FakeApi(answers())
    result = await NodeStatus(connect=api.connect).run({"node": "pve-b"}, field=HOMELAB)
    assert result == {"node": "pve-b", "online": False, "status": "offline"}
    assert api.calls == [("GET", "/nodes", {})]


async def test_a_node_missing_from_the_cluster_is_an_implement_error() -> None:
    api = FakeApi(answers(**{"GET /nodes": [{"node": "pve-a", "status": "online"}]}))
    with pytest.raises(ImplementError, match="node pve-b is not in the Proxmox cluster"):
        await NodeStatus(connect=api.connect).run({"node": "pve-b"}, field=HOMELAB)


async def test_a_node_list_in_an_unexpected_shape_is_an_implement_error() -> None:
    api = FakeApi(answers(**{"GET /nodes": {"errors": b"nope"}}))
    with pytest.raises(ImplementError, match="unexpected shape"):
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)


# Listing virtual machines


async def test_list_vms_sorts_the_machines_and_counts_the_ones_not_running() -> None:
    api = FakeApi(answers())
    result = obj(await ListVms(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB))
    assert result == {
        "node": "pve-a",
        "count": 2,
        "templates": 1,
        "running": 1,
        "not_running": 1,
        "not_running_vmids": [102],
        "statuses": {"running": 1, "stopped": 1},
        "vms": [
            {
                "vmid": 101,
                "name": "k3s-server-1",
                "status": "running",
                "template": False,
                "uptime_seconds": 3600,
                "cpus": 4.0,
                "cpu_percent": 20.0,
                "memory_bytes": 4 * GIB,
                "max_memory_bytes": 8 * GIB,
                "tags": ["k3s", "server"],
            },
            {
                "vmid": 102,
                "name": "k3s-agent-1",
                "status": "stopped",
                "template": False,
                "uptime_seconds": None,
                "cpus": 4.0,
                "cpu_percent": None,
                "memory_bytes": None,
                "max_memory_bytes": 8 * GIB,
                "tags": [],
            },
            {
                "vmid": 9000,
                "name": "ubuntu-template",
                "status": "stopped",
                "template": True,
                "uptime_seconds": None,
                "cpus": None,
                "cpu_percent": None,
                "memory_bytes": None,
                "max_memory_bytes": None,
                "tags": [],
            },
        ],
    }
    assert api.calls == [("GET", "/nodes/pve-a/qemu", {})]


async def test_an_empty_node_has_nothing_not_running() -> None:
    api = FakeApi(answers(**{"GET /nodes/pve-a/qemu": []}))
    result = obj(await ListVms(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB))
    assert result["count"] == 0
    assert result["not_running"] == 0


async def test_the_results_answer_maat_conditions() -> None:
    api = FakeApi(answers())
    status = await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    vms = await ListVms(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert Condition(path="online", op=Comparison.EQ, value=True).evaluate(status) == (True, True)
    assert Condition(path="memory_used_percent", op=Comparison.LT, value=90).evaluate(status) == (
        True,
        75.0,
    )
    assert Condition(path="storage_max_used_percent", op=Comparison.GE, value=80).evaluate(
        status
    ) == (True, 85.0)
    assert Condition(path="not_running", op=Comparison.EQ, value=0).evaluate(vms) == (False, 1)


# Scope: nodes and fields


@pytest.mark.parametrize("implement", [NodeStatus, ListVms, StartVm])
async def test_a_node_outside_the_field_is_refused_before_any_call(
    implement: type[Implement],
) -> None:
    api = FakeApi(answers())
    instance = implement(connect=api.connect)  # type: ignore[call-arg]
    verdict = weighed(instance.name) if instance.kind is ImplementKind.WRITE else None
    with pytest.raises(ImplementError, match=r"node pve-z is not one of field homelab-proxmox's"):
        await instance.run({"node": "pve-z", "vmid": 101}, field=HOMELAB, weighed=verdict)
    assert api.opened == []


@pytest.mark.parametrize(
    "field",
    [
        None,
        Field(name="k3s", kind=FieldKind.KUBERNETES, namespaces=("default",)),
        Field(name="bare", kind=FieldKind.PROXMOX),
    ],
    ids=["no-field", "kubernetes-field", "no-nodes"],
)
async def test_a_field_that_does_not_scope_the_call_is_refused(field: Field | None) -> None:
    api = FakeApi(answers())
    with pytest.raises(ImplementError, match=r"kind proxmox|lists no nodes"):
        await ListVms(connect=api.connect).run({"node": "pve-a"}, field=field)
    assert api.opened == []


async def test_the_node_argument_is_required() -> None:
    with pytest.raises(ImplementError, match="'node' is required"):
        await ListVms(connect=FakeApi().connect).run({}, field=HOMELAB)


@pytest.mark.parametrize(
    ("key", "value"),
    [("vmids", [101]), ("token_id", "${ID}"), ("token_secret", "${S}"), ("ca_file", "/ca.pem")],
)
def test_the_proxmox_keys_are_only_valid_on_a_proxmox_field(key: str, value: object) -> None:
    with pytest.raises(ValidationError, match=f"{key} is only valid when kind is proxmox"):
        Field.model_validate({"name": "svc", "kind": "service", key: value})


@pytest.mark.parametrize("key", ["token_id", "token_secret"])
def test_a_literal_token_is_refused(key: str) -> None:
    with pytest.raises(ValidationError, match="environment reference"):
        Field.model_validate({"name": "pve", "kind": "proxmox", key: SECRET})


def test_a_spell_refuses_a_literal_token_secret_without_echoing_it() -> None:
    field = {"name": "pve", "kind": "proxmox", "nodes": ["pve-a"], "token_secret": SECRET}
    text = yaml.safe_dump(spell_data(fields=[field], implements=["proxmox.list_vms"]))
    with pytest.raises(SpellError) as caught:
        parse_spell(text)
    assert caught.value.problems == (
        "spec.fields[0].token_secret: a secret must be an environment reference such as "
        "${VAR}, never a literal value",
    )
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("vmid", [0, -1, True, "101", 1.5])
def test_vmids_must_be_positive_whole_numbers(vmid: object) -> None:
    with pytest.raises(ValidationError):
        Field.model_validate({"name": "pve", "kind": "proxmox", "vmids": [vmid]})


# Starting a virtual machine


def start(api: FakeApi) -> StartVm:
    return StartVm(connect=api.connect)


UPID = "UPID:pve-a:0001:0002:0003:qmstart:102:ushabti@pve!vigil:"


async def test_a_start_sends_one_start_request_and_nothing_else() -> None:
    api = FakeApi(answers(**{"POST /nodes/pve-a/qemu/102/status/start": UPID}))
    result = await start(api).run(
        {"node": "pve-a", "vmid": 102}, field=HOMELAB, weighed=weighed("proxmox.start_vm")
    )
    assert result == {"node": "pve-a", "vmid": 102, "started": True, "task": UPID}
    # No status read first: a halt after the weighing has no second request to slip past.
    assert api.calls == [("POST", "/nodes/pve-a/qemu/102/status/start", {})]


async def test_proxmox_refusing_a_running_machine_is_explained() -> None:
    error = resource_error(500, "Internal Server Error", "VM 102 already running")
    api = FakeApi(answers(**{"POST /nodes/pve-a/qemu/102/status/start": error}))
    with pytest.raises(ImplementError, match=r"HTTP 500 .*VM 102 already running"):
        await start(api).run(
            {"node": "pve-a", "vmid": 102}, field=HOMELAB, weighed=weighed("proxmox.start_vm")
        )


async def test_a_vmid_the_field_does_not_list_is_refused_before_any_call() -> None:
    api = FakeApi(answers())
    with pytest.raises(ImplementError, match=r"vmid 9000 is not one of field homelab-proxmox's"):
        await start(api).run(
            {"node": "pve-a", "vmid": 9000}, field=HOMELAB, weighed=weighed("proxmox.start_vm")
        )
    assert api.opened == []


async def test_a_field_without_vmids_starts_nothing() -> None:
    field = HOMELAB.model_copy(update={"vmids": ()})
    with pytest.raises(ImplementError, match=r"vmids \(none\)"):
        start(FakeApi()).preview({"node": "pve-a", "vmid": 101}, field)


@pytest.mark.parametrize("vmid", [None, 0, -5, True, "102", 1.5])
async def test_a_start_needs_a_positive_whole_vmid(vmid: JsonValue) -> None:
    api = FakeApi(answers())
    with pytest.raises(ImplementError, match="vmid must be a positive whole number"):
        await start(api).run(
            {"node": "pve-a", "vmid": vmid}, field=HOMELAB, weighed=weighed("proxmox.start_vm")
        )
    assert api.opened == []


@pytest.mark.parametrize("verdict", [None, Verdict.DRY_RUN, Verdict.NEEDS_APPROVAL, Verdict.REJECT])
async def test_a_start_without_a_pass_verdict_never_reaches_proxmox(
    verdict: Verdict | None,
) -> None:
    api = FakeApi(answers())
    weighing = None if verdict is None else weighed("proxmox.start_vm", verdict)
    with pytest.raises(UnweighedWriteError):
        await start(api).run({"node": "pve-a", "vmid": 102}, field=HOMELAB, weighed=weighing)
    assert api.opened == []


def test_a_preview_names_the_request_and_reaches_nothing() -> None:
    api = FakeApi(answers())
    preview = start(api).preview({"node": "pve-a", "vmid": 102}, HOMELAB)
    assert preview == {
        "node": "pve-a",
        "vmid": 102,
        "method": "POST",
        "path": "/nodes/pve-a/qemu/102/status/start",
    }
    assert api.opened == []


def test_a_preview_refuses_what_the_run_would_refuse() -> None:
    with pytest.raises(ImplementError, match="node pve-z is not one of"):
        start(FakeApi()).preview({"node": "pve-z", "vmid": 102}, HOMELAB)


# Failures


def resource_error(status: int, message: str, content: str, errors: object = None) -> Any:
    return ResourceException(status, message, content, errors=errors)


async def test_an_api_error_names_the_status_and_the_detail() -> None:
    error = resource_error(403, "Forbidden", "Permission check failed", {"perm": "VM.PowerMgmt"})
    api = FakeApi(answers(**{"GET /nodes/pve-a/qemu": error}))
    with pytest.raises(ImplementError) as caught:
        await ListVms(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert str(caught.value) == (
        "proxmox.list_vms: Proxmox answered HTTP 403 (Forbidden): "
        "Permission check failed {'perm': 'VM.PowerMgmt'}"
    )
    assert caught.value.__cause__ is None


async def test_an_api_error_never_echoes_the_token_secret() -> None:
    error = resource_error(401, "Unauthorized", f"invalid token value {SECRET}", None)
    api = FakeApi(answers(**{"GET /nodes": error}))
    with pytest.raises(ImplementError) as caught:
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert SECRET not in str(caught.value)
    assert "********" in str(caught.value)


async def test_a_secret_across_the_cut_is_masked_before_cutting() -> None:
    error = resource_error(401, "Unauthorized", "x" * 290 + SECRET, None)
    api = FakeApi(answers(**{"GET /nodes": error}))
    with pytest.raises(ImplementError) as caught:
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert SECRET[:4] not in str(caught.value)
    assert str(caught.value).endswith("x" * 290 + "********")


async def test_a_status_message_is_scrubbed_and_cut_too() -> None:
    error = resource_error(401, f"Unauthorized {SECRET}" + "y" * 200, "denied")
    api = FakeApi(answers(**{"GET /nodes": error}))
    with pytest.raises(ImplementError) as caught:
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert SECRET not in str(caught.value)
    assert "y" * 100 not in str(caught.value)


async def test_a_long_detail_is_cut_short() -> None:
    error = resource_error(500, "Internal Server Error", "x" * 1000)
    api = FakeApi(answers(**{"GET /nodes": error}))
    with pytest.raises(ImplementError) as caught:
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert len(str(caught.value)) < 400


async def test_a_connection_failure_does_not_echo_the_server() -> None:
    error = requests.exceptions.ConnectionError("https://pve.example.invalid:8006 refused")
    api = FakeApi(answers(**{"GET /nodes": error}))
    with pytest.raises(ImplementError) as caught:
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert str(caught.value) == "proxmox.node_status: could not reach Proxmox (ConnectionError)"
    assert "example.invalid" not in str(caught.value)


async def test_a_certificate_failure_without_a_reason_points_at_ca_file() -> None:
    api = FakeApi(answers(**{"GET /nodes": requests.exceptions.SSLError("self-signed")}))
    with pytest.raises(ImplementError, match="set the field's ca_file"):
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)


def certificate_error(code: int, message: str) -> Exception:
    """A certificate failure wrapped the way requests and urllib3 wrap it."""
    import ssl

    import urllib3

    cause = ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] {message}")
    cause.verify_code = code
    cause.verify_message = message
    inner = urllib3.exceptions.SSLError(cause)
    inner.__cause__ = cause
    retry = urllib3.exceptions.MaxRetryError(None, "/api2/json/nodes", reason=inner)  # type: ignore[arg-type]
    outer: Exception = requests.exceptions.SSLError(retry)
    outer.__cause__ = retry
    return outer


@pytest.mark.parametrize(
    ("code", "message", "expected"),
    [
        (20, "unable to get local issuer certificate", "not signed by a trusted certificate"),
        (19, "self-signed certificate in certificate chain", "not signed by a trusted"),
        (
            62,
            "Hostname mismatch, certificate is not valid for 'pve.example.invalid'.",
            "host name or address is not one the certificate names",
        ),
        (64, "IP address mismatch, certificate is not valid for '192.0.2.10'.", "or address"),
        (10, "certificate has expired", "has expired"),
        (9, "certificate is not yet valid", "not valid yet"),
        (99, "something new pve.example.invalid", "set the field's ca_file"),
    ],
)
async def test_a_certificate_failure_says_why_without_naming_the_host(
    code: int, message: str, expected: str
) -> None:
    api = FakeApi(answers(**{"GET /nodes": certificate_error(code, message)}))
    with pytest.raises(ImplementError, match=expected) as caught:
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)
    assert "example.invalid" not in str(caught.value)
    assert "192.0.2.10" not in str(caught.value)
    assert str(caught.value).startswith(
        "proxmox.node_status: could not verify the Proxmox API's certificate (SSLError): "
    )


async def test_an_unexpected_error_is_not_swallowed() -> None:
    api = FakeApi(answers(**{"GET /nodes": KeyError("bug")}))
    with pytest.raises(KeyError):
        await NodeStatus(connect=api.connect).run({"node": "pve-a"}, field=HOMELAB)


# Reaching the API


def test_credentials_split_the_token_id_and_keep_the_secret_wrapped() -> None:
    credentials = credentials_for("proxmox.list_vms", HOMELAB)
    assert credentials.host == "pve.example.invalid:8006"
    assert credentials.user == "ushabti@pve"
    assert credentials.token_name == "vigil"
    assert credentials.token_secret.get_secret_value() == SECRET
    assert SECRET not in repr(credentials)
    assert credentials.verify is True


def test_a_ca_file_is_what_certificates_are_checked_against(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_PVE_CA", "/etc/ushabti/pve-root-ca.pem")
    field = HOMELAB.model_copy(update={"ca_file": "${TEST_PVE_CA}"})
    assert credentials_for("proxmox.list_vms", field).verify == "/etc/ushabti/pve-root-ca.pem"


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://pve.example.invalid", "pve.example.invalid"),
        ("https://pve.example.invalid:8006/", "pve.example.invalid:8006"),
        ("https://192.0.2.10:8006", "192.0.2.10:8006"),
        ("https://[2001:db8::1]:8006", "[2001:db8::1]:8006"),
    ],
)
def test_the_endpoint_becomes_a_host_and_port(
    monkeypatch: pytest.MonkeyPatch, url: str, host: str
) -> None:
    monkeypatch.setenv("TEST_PVE_URL", url)
    assert credentials_for("proxmox.list_vms", HOMELAB).host == host


@pytest.mark.parametrize(
    "url",
    [
        "http://pve.example.invalid:8006",
        "pve.example.invalid:8006",
        "https://user:pw@pve.example.invalid:8006",
        "https://pve.example.invalid:8006/api2/json",
        "https://pve.example.invalid:notaport",
    ],
)
def test_an_endpoint_that_is_not_a_plain_https_url_is_refused_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("TEST_PVE_URL", url)
    with pytest.raises(ImplementError, match="is not an https URL") as caught:
        credentials_for("proxmox.list_vms", HOMELAB)
    assert "example.invalid" not in str(caught.value).split("such as")[0]


@pytest.mark.parametrize("token_id", ["ushabti@pve", "ushabti!vigil", "@pve!vigil", "u@pve!"])
def test_a_token_id_not_in_the_proxmox_form_is_refused_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, token_id: str
) -> None:
    monkeypatch.setenv("TEST_PVE_TOKEN_ID", token_id)
    with pytest.raises(ImplementError, match="not in the form user@realm!name") as caught:
        credentials_for("proxmox.list_vms", HOMELAB)
    assert token_id not in str(caught.value)


def test_an_unset_secret_is_named_by_its_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_PVE_TOKEN_SECRET")
    with pytest.raises(ImplementError, match=r"\$\{TEST_PVE_TOKEN_SECRET\}"):
        credentials_for("proxmox.list_vms", HOMELAB)


@pytest.mark.parametrize(
    ("update", "problem"),
    [
        ({"endpoint": None}, "has no endpoint"),
        ({"token_id": None}, "needs token_id and token_secret"),
        ({"token_secret": None}, "needs token_id and token_secret"),
    ],
)
def test_a_field_missing_its_connection_is_explained(
    update: dict[str, object], problem: str
) -> None:
    with pytest.raises(ImplementError, match=problem):
        credentials_for("proxmox.list_vms", HOMELAB.model_copy(update=update))


def test_open_builds_a_token_client_that_checks_certificates() -> None:
    api = _open(credentials_for("proxmox.list_vms", HOMELAB))
    assert api._store["base_url"] == "https://pve.example.invalid:8006/api2/json"
    auth = api._backend.auth
    assert type(auth).__name__ == "ProxmoxHTTPApiTokenAuth"
    assert (auth.username, auth.token_name, auth.token_value) == ("ushabti@pve", "vigil", SECRET)
    assert auth.verify_ssl is True
    assert auth.timeout == 15


async def test_a_run_without_an_injected_client_uses_the_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ushabti.implements.proxmox as module

    api = FakeApi(answers())
    opened: list[object] = []

    def fake_open(credentials: object) -> Any:
        opened.append(credentials)
        return api.connect(HOMELAB)

    monkeypatch.setattr(module, "_open", fake_open)
    result = obj(await ListVms().run({"node": "pve-a"}, field=HOMELAB))
    assert result["count"] == 2
    assert len(opened) == 1


async def test_without_the_extra_the_implement_says_how_to_install_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "proxmoxer", None)
    with pytest.raises(MissingExtraError, match=r'pip install "ushabti\[proxmox\]"'):
        await ListVms().run({"node": "pve-a"}, field=HOMELAB)


# Registration


def test_the_registry_holds_the_three_proxmox_implements() -> None:
    registry = default_registry()
    kinds = {i.name: i.kind for i in implements()}
    assert kinds == {
        "proxmox.node_status": ImplementKind.READ,
        "proxmox.list_vms": ImplementKind.READ,
        "proxmox.start_vm": ImplementKind.WRITE,
    }
    assert all(name in registry for name in kinds)


@pytest.mark.parametrize("implement", [NodeStatus, ListVms])
async def test_the_reads_need_no_verdict_but_refuse_a_failed_one(
    implement: type[Implement],
) -> None:
    api = FakeApi(answers())
    instance = implement(connect=api.connect)  # type: ignore[call-arg]
    assert await instance.run({"node": "pve-a"}, field=HOMELAB)
    with pytest.raises(UnweighedWriteError):
        await instance.run(
            {"node": "pve-a"}, field=HOMELAB, weighed=weighed(instance.name, Verdict.REJECT)
        )

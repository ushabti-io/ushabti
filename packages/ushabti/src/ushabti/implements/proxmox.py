"""Proxmox implements: nodes and virtual machines through the Proxmox VE API.

Two read implements and one write implement. All three need the ``proxmox``
extra, which is proxmoxer: pip install "ushabti[proxmox]". The extra is
imported only when an implement runs, so the core imports without it.

The field (the target) names the API, the nodes an ushabti tends, an API token,
and the virtual machines it may start::

    fields:
      - name: homelab-proxmox
        kind: proxmox
        endpoint: ${PROXMOX_URL}            # https://pve.example.invalid:8006
        token_id: ${PROXMOX_TOKEN_ID}       # user@realm!name
        token_secret: ${PROXMOX_TOKEN_SECRET}
        ca_file: /etc/ushabti/pve-root-ca.pem
        nodes: [pve-node-1, pve-node-2]
        vmids: [101, 102]                   # what proxmox.start_vm may start

Only API tokens are supported, never a password, and the token is always an
environment reference. Certificates are always checked: against ``ca_file``
when it is set, otherwise against the CA bundle that requests uses (certifi).
Set ``ca_file`` only when the API serves the certificate the cluster's own CA
signs. When it serves a certificate from a public CA, such as a Let's Encrypt
certificate that ACME or Tailscale issued, leave ``ca_file`` out and use the
host name that certificate names in ``endpoint``. An implement refuses
a node the field does not list before it makes any call, and
``proxmox.start_vm`` refuses a virtual machine the field does not list in
``vmids``.

Results are shaped for Ma'at conditions. ``proxmox.node_status`` exposes
``online`` and, for an online node, ``memory_used_percent``,
``rootfs_used_percent``, and ``storage_max_used_percent``. ``proxmox.list_vms``
exposes ``not_running``, the virtual machines that are not running, templates
excluded.

proxmoxer is synchronous, so each call runs in a worker thread.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final, cast
from urllib.parse import urlsplit

from pydantic import JsonValue, SecretStr

from ushabti.errors import ImplementError, MissingExtraError, UnresolvedEnvError, UshabtiError
from ushabti.field import Field, FieldKind
from ushabti.implements import Implement, ImplementKind, text_argument
from ushabti.spell import expand_env, resolve_optional

TIMEOUT_SECONDS: Final = 15
_DETAIL_LIMIT: Final = 300
_REASON_LIMIT: Final = 60
_MASK: Final = "********"

_NODE: dict[str, JsonValue] = {
    "type": "string",
    "description": "Name of the Proxmox node. Must be one of the field's nodes.",
}
_VMID: dict[str, JsonValue] = {
    "type": "integer",
    "minimum": 1,
    "description": "Numeric id of the virtual machine. Must be one of the field's vmids.",
}


@dataclass(frozen=True, slots=True)
class Credentials:
    """What reaching one field's API takes, resolved from the environment."""

    host: str
    """The API's host and port, as proxmoxer wants it, such as ``pve.example.invalid:8006``."""

    user: str
    """The token's user, such as ``ushabti@pve``."""

    token_name: str
    """The token's name, the part after the ``!``."""

    token_secret: SecretStr
    """The token's secret. Kept wrapped so it never prints."""

    verify: str | bool
    """The ``ca_file`` path, or True for the system's trust store. Never False."""


Connect = Callable[[Field], Any]
"""Opens the field's API: returns a proxmoxer ``ProxmoxAPI``, or a fake in tests."""


class _ProxmoxImplement(Implement):
    """What the Proxmox implements share: the node check and the connection."""

    kind: ClassVar[ImplementKind] = ImplementKind.READ

    def __init__(self, *, connect: Connect | None = None) -> None:
        # Only tests give one: a fake API that answers without a host.
        self._connect = connect

    def _scope(self, arguments: Mapping[str, JsonValue], field: Field | None) -> tuple[Field, str]:
        """The field and the node argument, refused unless the field lists the node."""
        node = text_argument(self.name, arguments, "node")
        if field is None or field.kind is not FieldKind.PROXMOX:
            raise ImplementError(
                f"{self.name} needs a field of kind proxmox; "
                "name one on the assertion or the summons"
            )
        if not field.nodes:
            raise ImplementError(
                f"{self.name}: field {field.name} lists no nodes; add the ones it tends"
            )
        if node not in field.nodes:
            raise ImplementError(
                f"{self.name}: node {node} is not one of field {field.name}'s nodes "
                f"({', '.join(field.nodes)})"
            )
        return field, node

    async def _call[T](self, field: Field, request: Callable[[Any], T]) -> T:
        """Open the API, make the requests in a worker thread, and explain the failures."""
        # Known before any call, so a failure can be scrubbed of it.
        secret = resolve_optional(field.token_secret)
        try:
            if self._connect is None:
                api = _open(credentials_for(self.name, field))
            else:
                api = self._connect(field)
            return await asyncio.to_thread(request, api)
        except UshabtiError:
            raise
        except Exception as error:
            explained = _explain(self.name, error, secret)
            if explained is None:
                raise
            raise explained from None


class NodeStatus(_ProxmoxImplement):
    """One node: whether it is online, and its CPU, memory, disks, and storage."""

    name: ClassVar[str] = "proxmox.node_status"
    description: ClassVar[str] = (
        "Get the status of a Proxmox node. Returns `online`, and for an online node its "
        "uptime, CPU use, load average, memory, swap, and root disk, each with a used "
        "percentage, and every enabled storage with its use. `memory_used_percent`, "
        "`rootfs_used_percent`, and `storage_max_used_percent` sit at the top level."
    )
    parameters: ClassVar[Mapping[str, JsonValue]] = {
        "type": "object",
        "properties": {"node": _NODE},
        "required": ["node"],
        "additionalProperties": False,
    }

    async def _run(self, arguments: Mapping[str, JsonValue], field: Field | None) -> JsonValue:
        field, node = self._scope(arguments, field)

        def request(api: Any) -> tuple[Any, Any, Any]:
            # The cluster's list knows a node that is down; the node's own status does not.
            listed = api.nodes.get()
            entry = _find_node(self.name, listed, node)
            if entry.get("status") != "online":
                return entry, None, None
            status = api.nodes(node).status.get()
            storage = api.nodes(node).storage.get(enabled=1)
            return entry, status, storage

        entry, status, storage = await self._call(field, request)
        return _node_status(node, entry, status, storage)


class ListVms(_ProxmoxImplement):
    """The virtual machines on one node, with their state."""

    name: ClassVar[str] = "proxmox.list_vms"
    description: ClassVar[str] = (
        "List the QEMU virtual machines on a Proxmox node with their state. Returns each "
        "machine's vmid, name, status, uptime, CPU and memory use, and tags, the count, "
        "how many are running, and `not_running` (machines not running, templates "
        "excluded) with their vmids."
    )
    parameters: ClassVar[Mapping[str, JsonValue]] = {
        "type": "object",
        "properties": {"node": _NODE},
        "required": ["node"],
        "additionalProperties": False,
    }

    async def _run(self, arguments: Mapping[str, JsonValue], field: Field | None) -> JsonValue:
        field, node = self._scope(arguments, field)

        def request(api: Any) -> Any:
            return api.nodes(node).qemu.get()

        listed = await self._call(field, request)
        return _vms(node, listed)


class StartVm(_ProxmoxImplement):
    """Start one stopped virtual machine the field lists."""

    name: ClassVar[str] = "proxmox.start_vm"
    kind: ClassVar[ImplementKind] = ImplementKind.WRITE
    description: ClassVar[str] = (
        "Start a stopped virtual machine on a Proxmox node. The vmid must be one of the "
        "field's vmids. Sends one start request; Proxmox refuses a machine that is "
        "already running and a template. Returns the id of the Proxmox task that "
        "starts it."
    )
    parameters: ClassVar[Mapping[str, JsonValue]] = {
        "type": "object",
        "properties": {"node": _NODE, "vmid": _VMID},
        "required": ["node", "vmid"],
        "additionalProperties": False,
    }

    def _target(
        self, arguments: Mapping[str, JsonValue], field: Field | None
    ) -> tuple[Field, str, int]:
        """The field, the node, and the vmid, refused unless the field lists both."""
        field, node = self._scope(arguments, field)
        vmid = arguments.get("vmid")
        if isinstance(vmid, bool) or not isinstance(vmid, int) or vmid < 1:
            raise ImplementError(f"{self.name}: vmid must be a positive whole number")
        if vmid not in field.vmids:
            listed = ", ".join(str(v) for v in field.vmids) or "none"
            raise ImplementError(
                f"{self.name}: vmid {vmid} is not one of field {field.name}'s vmids ({listed}); "
                "list the machines this spell may start"
            )
        return field, node, vmid

    def preview(self, arguments: Mapping[str, JsonValue], field: Field | None) -> JsonValue:
        _, node, vmid = self._target(arguments, field)
        return {"node": node, "vmid": vmid, "method": "POST", "path": _start_path(node, vmid)}

    async def _run(self, arguments: Mapping[str, JsonValue], field: Field | None) -> JsonValue:
        field, node, vmid = self._target(arguments, field)

        # One request and no status read first: a halt that lands after the
        # weighing then has no second request to slip past. Proxmox refuses a
        # machine that is already running, and a template, on its own.
        def request(api: Any) -> Any:
            return api.nodes(node).qemu(vmid).status.start.post()

        task = await self._call(field, request)
        return {"node": node, "vmid": vmid, "started": True, "task": _text(task)}


def implements() -> tuple[Implement, ...]:
    return (NodeStatus(), ListVms(), StartVm())


# Reaching the API


def credentials_for(name: str, field: Field) -> Credentials:
    """The field's endpoint, token, and CA file, resolved from the environment.

    No message names a resolved value: the endpoint or the token id could be
    private, and the secret must never be echoed.
    """
    if not field.endpoint:
        raise ImplementError(
            f"{name}: field {field.name} has no endpoint; set it to the Proxmox API URL, "
            "usually as ${PROXMOX_URL}"
        )
    if not field.token_id or not field.token_secret:
        raise ImplementError(
            f"{name}: field {field.name} needs token_id and token_secret, as environment "
            "references such as ${PROXMOX_TOKEN_ID} and ${PROXMOX_TOKEN_SECRET}"
        )
    try:
        endpoint = expand_env(field.endpoint)
        token_id = expand_env(field.token_id)
        secret = expand_env(field.token_secret)
        ca_file = None if field.ca_file is None else expand_env(field.ca_file)
    except UnresolvedEnvError as error:
        raise ImplementError(f"{name}: field {field.name}: {error}") from None
    return Credentials(
        host=_host(name, field, endpoint),
        user=_token_part(name, field, token_id, user=True),
        token_name=_token_part(name, field, token_id, user=False),
        token_secret=SecretStr(secret),
        verify=ca_file or True,
    )


def _host(name: str, field: Field, endpoint: str) -> str:
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        parts, port = None, None
    if (
        parts is None
        or parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ImplementError(
            f"{name}: field {field.name}'s endpoint is not an https URL with a host and an "
            "optional port, such as https://pve.example.invalid:8006"
        )
    host = parts.hostname
    if ":" in host:  # IPv6
        host = f"[{host}]"
    return host if port is None else f"{host}:{port}"


def _token_part(name: str, field: Field, token_id: str, *, user: bool) -> str:
    owner, bang, token = token_id.rpartition("!")
    if not bang or "@" not in owner or not owner.split("@", 1)[0] or not token:
        raise ImplementError(
            f"{name}: field {field.name}'s token_id is not in the form user@realm!name"
        )
    return owner if user else token


def _open(credentials: Credentials) -> Any:
    """A proxmoxer client for the field. It makes no request until one is asked for."""
    try:
        from proxmoxer import ProxmoxAPI  # type: ignore[import-untyped]
    except ImportError as error:
        raise MissingExtraError("proxmox", "proxmoxer") from error
    return ProxmoxAPI(
        credentials.host,
        backend="https",
        user=credentials.user,
        token_name=credentials.token_name,
        token_value=credentials.token_secret.get_secret_value(),
        verify_ssl=credentials.verify,
        timeout=TIMEOUT_SECONDS,
    )


def _explain(name: str, error: Exception, secret: str | None) -> ImplementError | None:
    """The ImplementError for a failure of the client, or None when the error is not one."""
    try:
        import requests
        from proxmoxer.core import ResourceException  # type: ignore[import-untyped]
    except ImportError:  # pragma: no cover  (only with the extra half installed)
        return None
    if isinstance(error, ResourceException):
        # proxmoxer fills status_message from a fixed table of reason phrases, not
        # from the server, but it is scrubbed and cut too in case that changes.
        reason = _scrub(str(error.status_message or ""), secret)[:_REASON_LIMIT]
        detail = _detail(error, secret)
        return ImplementError(
            f"{name}: Proxmox answered HTTP {error.status_code} ({reason}): {detail}"
        )
    if isinstance(error, requests.exceptions.SSLError):
        return ImplementError(
            f"{name}: could not verify the Proxmox API's certificate (SSLError): "
            f"{_certificate_reason(error)}"
        )
    if isinstance(error, requests.exceptions.RequestException | TimeoutError | OSError):
        # The error text can carry the server address; the type name is enough.
        return ImplementError(f"{name}: could not reach Proxmox ({type(error).__name__})")
    return None


_NAME_MISMATCH: Final = frozenset({62, 64})  # host name, IP address
_UNTRUSTED: Final = frozenset({2, 18, 19, 20, 21})
_EXPIRED: Final = 10
_NOT_YET_VALID: Final = 9


def _certificate_reason(error: BaseException) -> str:
    """Why the certificate check failed, in words of our own.

    OpenSSL's own message can name the host, so only its verify code is read,
    from the ``ssl.SSLCertVerificationError`` somewhere in the error's chain.
    """
    code = _verify_code(error)
    if code in _NAME_MISMATCH:
        return (
            "the endpoint's host name or address is not one the certificate names; "
            "use a name it lists in the field's endpoint"
        )
    if code in _UNTRUSTED:
        return (
            "it is not signed by a trusted certificate authority (unable to get the "
            "issuer certificate); set the field's ca_file to the authority that signs "
            "it, or, if the API serves a public certificate such as Let's Encrypt's, "
            "leave ca_file out and use the host name that certificate names"
        )
    if code == _EXPIRED:
        return "the certificate has expired"
    if code == _NOT_YET_VALID:
        return "the certificate is not valid yet; check the clocks"
    return "set the field's ca_file to the certificate authority that signs it"


def _verify_code(error: BaseException) -> int | None:
    """The verify code of the first certificate error in the chain, if any."""
    import ssl

    seen: set[int] = set()
    pending: list[object] = [error]
    while pending:
        current = pending.pop(0)
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            code = getattr(current, "verify_code", None)
            return code if isinstance(code, int) else None
        # requests and urllib3 wrap the ssl error in args, reason, and causes.
        pending.extend(current.args)
        pending.extend((getattr(current, "reason", None), current.__cause__, current.__context__))
    return None


def _detail(error: Any, secret: str | None) -> str:
    """The error's content and errors, scrubbed of the secret, then cut short.

    Scrubbing comes first, so a secret that straddles the cut is still masked whole.
    """
    parts = [str(error.content or "").strip()]
    if error.errors:
        parts.append(str(error.errors))
    detail = _scrub(" ".join(part for part in parts if part), secret)
    return detail[:_DETAIL_LIMIT] or "no detail given"


def _scrub(text: str, secret: str | None) -> str:
    """The text with the token secret masked, should the server ever echo it."""
    return text.replace(secret, _MASK) if secret else text


# Shaping the results


def _find_node(name: str, listed: Any, node: str) -> Mapping[str, Any]:
    if not isinstance(listed, list):
        raise ImplementError(f"{name}: Proxmox answered the node list in an unexpected shape")
    for entry in listed:
        if isinstance(entry, Mapping) and entry.get("node") == node:
            return entry
    raise ImplementError(f"{name}: node {node} is not in the Proxmox cluster")


def _node_status(
    node: str, entry: Mapping[str, Any], status: Any, storage: Any
) -> dict[str, JsonValue]:
    state = _text(entry.get("status")) or "unknown"
    if not isinstance(status, Mapping):
        return {"node": node, "online": False, "status": state}
    memory = _usage(status.get("memory"))
    swap = _usage(status.get("swap"))
    rootfs = _usage(status.get("rootfs"))
    stores = (
        [_storage(item) for item in storage if isinstance(item, Mapping)]
        if isinstance(storage, list)
        else []
    )
    percents = [p for s in stores if isinstance(p := s.get("used_percent"), float)]
    cpuinfo = status.get("cpuinfo")
    cpus = _int(cpuinfo.get("cpus")) if isinstance(cpuinfo, Mapping) else None
    load = status.get("loadavg")
    return {
        "node": node,
        "online": True,
        "status": state,
        "uptime_seconds": _int(status.get("uptime")),
        "cpu_percent": _percent_of_fraction(status.get("cpu")),
        "cpus": cpus,
        "load_average": [_float(v) for v in load] if isinstance(load, list) else [],
        "memory": memory,
        "swap": swap,
        "rootfs": rootfs,
        "memory_used_percent": memory["used_percent"],
        "rootfs_used_percent": rootfs["used_percent"],
        "storage_max_used_percent": max(percents) if percents else None,
        "storage": cast("list[JsonValue]", stores),
        "pve_version": _text(status.get("pveversion")),
    }


def _usage(data: Any) -> dict[str, JsonValue]:
    total = _int(data.get("total")) if isinstance(data, Mapping) else None
    used = _int(data.get("used")) if isinstance(data, Mapping) else None
    return {"total_bytes": total, "used_bytes": used, "used_percent": _percent(used, total)}


def _storage(item: Mapping[str, Any]) -> dict[str, JsonValue]:
    total, used = _int(item.get("total")), _int(item.get("used"))
    return {
        "name": _text(item.get("storage")),
        "type": _text(item.get("type")),
        "active": bool(item.get("active")),
        "shared": bool(item.get("shared")),
        "total_bytes": total,
        "used_bytes": used,
        "used_percent": _percent(used, total),
    }


def _vms(node: str, listed: Any) -> dict[str, JsonValue]:
    if not isinstance(listed, list):
        raise ImplementError(
            "proxmox.list_vms: Proxmox answered the machine list in an unexpected shape"
        )
    machines = sorted(
        (_vm(item) for item in listed if isinstance(item, Mapping)),
        key=lambda vm: vm["vmid"] if isinstance(vm["vmid"], int) else 0,
    )
    guests = [vm for vm in machines if not vm["template"]]
    not_running = [vm["vmid"] for vm in guests if vm["status"] != "running"]
    counted = Counter(str(vm["status"] or "unknown") for vm in guests)
    statuses: dict[str, JsonValue] = dict(sorted(counted.items()))
    return {
        "node": node,
        "count": len(guests),
        "templates": len(machines) - len(guests),
        "running": sum(1 for vm in guests if vm["status"] == "running"),
        "not_running": len(not_running),
        "not_running_vmids": not_running,
        "statuses": statuses,
        "vms": cast("list[JsonValue]", machines),
    }


def _vm(item: Mapping[str, Any]) -> dict[str, JsonValue]:
    tags = _text(item.get("tags"))
    return {
        "vmid": _int(item.get("vmid")),
        "name": _text(item.get("name")),
        "status": _text(item.get("status")),
        "template": bool(item.get("template")),
        "uptime_seconds": _int(item.get("uptime")),
        "cpus": _float(item.get("cpus")),
        "cpu_percent": _percent_of_fraction(item.get("cpu")),
        "memory_bytes": _int(item.get("mem")),
        "max_memory_bytes": _int(item.get("maxmem")),
        "tags": [t for t in tags.replace(",", ";").split(";") if t] if tags else [],
    }


def _start_path(node: str, vmid: int) -> str:
    return f"/nodes/{node}/qemu/{vmid}/status/start"


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _percent(used: int | None, total: int | None) -> float | None:
    if used is None or not total:
        return None
    return round(used / total * 100, 1)


def _percent_of_fraction(value: Any) -> float | None:
    fraction = _float(value)
    return None if fraction is None else round(fraction * 100, 1)

"""A field: a target an ushabti tends."""

from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import Field as Constraint
from pydantic import NonNegativeInt, PositiveInt, StrictInt, model_validator

from ushabti._base import Name, SecretReference, StrictModel

DEFAULT_MIN_REPLICAS: Final = 1
DEFAULT_MAX_REPLICAS: Final = 10


class FieldKind(StrEnum):
    KUBERNETES = "kubernetes"
    PROXMOX = "proxmox"
    PROMETHEUS = "prometheus"
    SERVICE = "service"


class Field(StrictModel):
    """A target an ushabti tends: a K3s cluster, a namespace, a Proxmox node, a service."""

    name: Name
    """Name of the field. A summons (a unit of work) refers to a field by this name."""

    kind: FieldKind
    """What the field is: `kubernetes`, `proxmox`, `prometheus`, or `service`."""

    namespaces: tuple[str, ...] = ()
    """Kubernetes namespaces to tend. The Kubernetes implements refuse any other
    namespace. Only valid when `kind` is `kubernetes`."""

    context: str | None = None
    """Kubeconfig context to reach the cluster through when the ushabti runs outside
    it. Inside a cluster the pod's service account is used and this is ignored. Only
    valid when `kind` is `kubernetes`."""

    min_replicas: NonNegativeInt | None = None
    """Fewest replicas `kubernetes.scale_deployment` may set. Default 1, so a
    deployment is never scaled to nothing unless this says 0. The chart's
    admission policy has its own bound, `agent.rbac.scale`. Only valid when
    `kind` is `kubernetes`."""

    max_replicas: PositiveInt | None = None
    """Most replicas `kubernetes.scale_deployment` may set. Default 10. Only valid
    when `kind` is `kubernetes`."""

    nodes: tuple[str, ...] = ()
    """Proxmox node names to tend. The Proxmox implements refuse any other node.
    Only valid when `kind` is `proxmox`."""

    vmids: tuple[Annotated[StrictInt, Constraint(gt=0)], ...] = ()
    """Numeric ids of the virtual machines `proxmox.start_vm` may start. It starts
    nothing that is not listed, so a machine stopped on purpose stays stopped
    unless the spell names it. The read implements see every machine on the
    field's nodes. Only valid when `kind` is `proxmox`."""

    token_id: SecretReference | None = None
    """Proxmox API token id, in the form `user@realm!name`, as an environment
    reference such as `${PROXMOX_TOKEN_ID}`. Only valid when `kind` is `proxmox`."""

    token_secret: SecretReference | None = None
    """Proxmox API token secret, as an environment reference such as
    `${PROXMOX_TOKEN_SECRET}`. Only valid when `kind` is `proxmox`."""

    ca_file: str | None = None
    """Path to a PEM file of the certificate authorities that sign the Proxmox
    API's certificate, such as a copy of the cluster's `pve-root-ca.pem`. May be
    an environment reference; an unset one is an error, not "no file". Without
    it the CA bundle of the `requests` library (certifi) is used. Leave it out
    when the API serves a public certificate, such as a Let's Encrypt one that
    ACME or Tailscale issued, and use the host name that certificate names in
    `endpoint`. There is no way to turn certificate checks off. Only valid when
    `kind` is `proxmox`."""

    endpoint: str | None = None
    """Base URL of the field, usually an environment reference such as
    `${PROMETHEUS_URL}`. For Proxmox, the API's `https://` URL with its port,
    such as `https://pve.example.invalid:8006`."""

    @model_validator(mode="after")
    def _keys_match_kind(self) -> Self:
        if self.namespaces and self.kind is not FieldKind.KUBERNETES:
            raise ValueError("namespaces is only valid when kind is kubernetes")
        if self.nodes and self.kind is not FieldKind.PROXMOX:
            raise ValueError("nodes is only valid when kind is proxmox")
        if self.kind is not FieldKind.PROXMOX:
            for key in ("vmids", "token_id", "token_secret", "ca_file"):
                if getattr(self, key):
                    raise ValueError(f"{key} is only valid when kind is proxmox")
        if self.context is not None and self.kind is not FieldKind.KUBERNETES:
            raise ValueError("context is only valid when kind is kubernetes")
        if self.kind is not FieldKind.KUBERNETES and (
            self.min_replicas is not None or self.max_replicas is not None
        ):
            raise ValueError("min_replicas and max_replicas are only valid when kind is kubernetes")
        if self.replica_bounds[0] > self.replica_bounds[1]:
            low, high = self.replica_bounds
            raise ValueError(f"min_replicas ({low}) is greater than max_replicas ({high})")
        return self

    @property
    def replica_bounds(self) -> tuple[int, int]:
        """The fewest and most replicas a scale may set, with the defaults filled in."""
        low = DEFAULT_MIN_REPLICAS if self.min_replicas is None else self.min_replicas
        high = DEFAULT_MAX_REPLICAS if self.max_replicas is None else self.max_replicas
        return low, high

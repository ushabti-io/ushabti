# Changelog

Notable changes to Ushabti, newest first. The three packages share one version,
and a release is a `v*` tag pushed by a maintainer; [CONTRIBUTING.md](CONTRIBUTING.md)
has the steps. Entries name the pull request that made the change.

## Unreleased

## 0.1.0.dev4 (2026-12-15)

An ushabti (one agent instance) can now watch a Proxmox node and its virtual
machines, and start a stopped machine that its field lists. The agent image
carries the `proxmox` extra. Writes stay off by default: `dry_run` is true.

- SDK: a Proxmox certificate error now says why the check failed (an
  untrusted issuer, a host name the certificate does not name, or an expired
  certificate) without naming the host, and the docs say when to leave
  `ca_file` out: when the API serves a public certificate such as a
  Let's Encrypt one from ACME or Tailscale (#59).
- SDK: the Proxmox implements are built. `proxmox.node_status` and
  `proxmox.list_vms` read a node and its virtual machines, and
  `proxmox.start_vm` starts a stopped machine that the field lists in the new
  `vmids` key. A proxmox field takes `token_id` and `token_secret` as
  environment references, and an optional `ca_file`; there is no password
  auth and no way to skip the certificate check. The agent image installs the
  `proxmox` extra (#58).

## 0.1.0.dev3 (2026-12-14)

An ushabti (one agent instance) can now restart and scale a deployment, behind
the weighing (the safety gate) and, in the Helm chart, an admission policy. An
operator can approve or deny a call that waits for approval. Writes stay off by
default: `dry_run` is true.

- Agent: a vigil summons reason now says what is wrong first, as
  `does not hold: observed 1, expected value eq 0.`, then labels the
  assertion's description with `Healthy:`. A whole-number observation reads
  as `1`, not `1.0`. When the observation holds labelled Prometheus series,
  the reason names up to five of them. The `metrics-watcher` example keeps
  the `namespace` and `deployment` labels so its summons can name the
  deployment (#56).
- Images: the agent and overseer images run on `python:3.15-slim` (#50).
- Agent: an operator can approve or deny a call that the weighing escalated
  with `NEEDS_APPROVAL`, through `GET /approvals`,
  `POST /summons/{id}/approve` and `/deny`, or `ushabti approve` and
  `ushabti deny`; an overseer forwards them to the ushabti that holds the
  summons. The decision is written to Papyrus first, then an approved call is
  weighed again and runs only on `PASS`, once. A halt refuses an approval, a
  call older than the new `approval_window_minutes` (60 by default) expires,
  and waiting calls are rebuilt from Papyrus after a restart (#49).
- SDK: `kubernetes.restart_deployment` and `kubernetes.scale_deployment` are
  built. A restart sets only the pod template's
  `kubectl.kubernetes.io/restartedAt` annotation; a scale patches
  `deployments/scale` within the field's new `min_replicas` and
  `max_replicas` (1 and 10 by default). Both refuse a namespace the field does
  not list before any call. Implements gain `preview`, and a `DRY_RUN` verdict
  now records the exact patch a write would have sent as `would_send`, or why
  it would fail as `would_fail` (#48).
- Helm: with `agent.rbac.allowWrite: true`, the chart installs
  ValidatingAdmissionPolicies that let the ushabti's ServiceAccount change a
  deployment in one way only, the `kubectl.kubernetes.io/restartedAt`
  annotation on its pod template, and scale it only through `deployments/scale`
  within `agent.rbac.scale.minReplicas` and `maxReplicas` (1 and 10 by
  default). Writes now need Kubernetes 1.30 or newer. CI proves the policies
  on kind (#47).
- Images: each release pushes the agent and overseer images for `linux/amd64`
  and `linux/arm64` as one manifest list, so they run on Raspberry Pi and other
  arm64 nodes. The release starts each platform's image before pushing (#46).
- Helm: an `agent.secretEnv` entry takes `optional: true`, so a Secret that
  does not exist yet no longer holds the pod in `CreateContainerConfigError`.
  The variable stays unset until the pod restarts after the Secret appears.
  The admin token stays required (#45).
- Two metrics: `ushabti_assertion_status{assertion, status}` is 1 for each
  assertion's current Ma'at status, and `ushabti_last_vigil_timestamp_seconds`
  is the time of the last tick, so "which assertion is out of balance" and
  "how long since the vigil ran" are answered by Prometheus (#31).
- Helm: `metrics.grafanaDashboard.enabled` ships the "Ushabti vigil" Grafana
  dashboard as a ConfigMap for the kube-prometheus-stack sidecar: each
  ushabti's scrape, halt, time since the last vigil, isfet and omens, the
  status of every assertion, verdicts and actions per hour, and the log feed
  from Loki (#31).
- Helm: the chart ships no spell. `spells` and `ushabti` are empty by default,
  so an install renders exactly the spells it is given, and `helm template`
  with no spell fails with a message that says to add one. Before, a default
  `k3s-watcher` spell that lists a write implement was merged into every
  install unless it was set to `null` (#44).
- Helm: the chart `version` moves with every release, in the SemVer form of the
  package version: `0.1.0-dev.2` for `0.1.0.dev2`. The release workflow refuses
  a tag that does not match `Chart.yaml` (#44).

## 0.1.0.dev2 (2026-11-13)

The vigil (the monitoring loop) can be watched without a shell into the pod.

- `GET /papyrus` reads Papyrus (the audit log) as NDJSON, oldest first, with
  `event`, `since`, `summons`, `assertion`, and `limit` filters. `GET /summons`
  lists the summonses an ushabti remembers, newest first. Both need the admin
  token. Nothing new can write to Papyrus (#24).
- Every Papyrus event except ticks, halt, and resume also goes to the process
  log as a trimmed structured line at `info`; isfet (drift now) and a summons
  that fails or is escalated log at `warning`; a tick logs its counts. No
  observation data, call arguments, or action results are logged (#27).
- Helm: `metrics.serviceMonitor.enabled` renders a ServiceMonitor for the
  ushabti Services and lets the Prometheus namespace through the NetworkPolicy
  (#26).

## 0.1.0.dev1 (2026-11-13)

The first release with implements (tools) that reach real systems.

- `prometheus.query` and `prometheus.query_range` over the Prometheus HTTP
  API, with results shaped for Ma'at (desired state) conditions: `value` for
  one sample, `first`, `last`, `min`, and `max` for one series (#4).
- `kubernetes.list_pods` and `kubernetes.get_deployment` through the Kubernetes
  client's async API. A field's `namespaces` bound every call, and a new
  `context` key names a kubeconfig context for runs outside the cluster.
  Results expose `not_ready` and `missing` for Ma'at conditions (#14).
- Example spells `metrics-watcher.yaml` and `workloads-watcher.yaml`.
- The agent image installs the `prometheus` and `kubernetes` extras.
- Repository: `AGENTS.md` and a `CLAUDE.md` that imports it (#3); secret and
  private-detail scanning in pre-commit and CI (#13); a ruleset on `main` that
  requires a pull request and the `All checks` status, and lets only an admin
  create a `v*` tag (#15).

## 0.1.0.dev0 (2026-11-09)

The scaffold. Spells, implements, the weighing (the safety gate), Papyrus, and
the fake, Anthropic, and OpenAI-compatible model providers in the SDK; the
agent runtime with its CLI and HTTP API; the overseer with its registry,
decades, and routing; Dockerfiles, Compose files, and the Helm chart; the docs;
CI and release workflows. Every Kubernetes, Proxmox, and Prometheus implement
was a declared stub. Only the SDK is published to PyPI; the agent and the
overseer ship as container images.

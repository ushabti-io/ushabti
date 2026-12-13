# The first vigil on a real cluster

What happened when one ushabti (an agent instance running one spell) first ran
on a real cluster, and what the chart got wrong there. This is the record that
issue #6 asks for. It covers November 2026, releases `0.1.0.dev0` to
`0.1.0.dev2`.

## The setup

- A homelab K3s cluster with amd64 nodes, Longhorn for volumes, and
  kube-prometheus-stack for metrics. Flux installs the chart from a
  `GitRepository` pinned to a release tag, through a `HelmRelease`.
- `mode: solo`, one ushabti running the `metrics-watcher` spell from
  [`examples/spells`](../examples/spells/metrics-watcher.yaml). It lists only
  `prometheus.query` and `prometheus.query_range`, both read implements (tools
  that only read).
- `dry_run: true`. `agent.rbac.create: false`, because the spell never calls
  the Kubernetes API, so the pod's service account has no API access at all.
- The admin token and the model key come from Secrets that an external secret
  operator syncs. The values hold references only.

## Stage 1: the chart on a cluster, with the fake model

Release `0.1.0.dev0`, `agent.model: fake`, no model key. The point was to prove
the chart itself, at no model cost. Its Prometheus implements were still stubs,
so every observation was recorded as `"ok": false` with a stub error. That was
expected.

What held, checked on the cluster:

- Flux installed the release on the first attempt.
- The pod became Ready with no restarts, and `/healthz` returned 200 through a
  port-forward.
- Kubelet probes pass the chart's NetworkPolicy.
- The Papyrus volume mounts on Longhorn with `fsGroup: 10001`.

What was checked only outside the cluster: Papyrus (the audit log) survives a
restart. The released image, run locally on a volume, kept the log and came
back `halted: true` after a halt, both on a container restart and in a fresh
container. On the cluster this is still open; it needs a halt, a pod restart,
and a read of `/healthz`.

## Stage 2: the Anthropic provider, still dry_run

Release `0.1.0.dev1`, with real Prometheus implements. `agent.model` was
removed, so the spell's `anthropic` provider applies, with the key from a
Secret through `agent.secretEnv` and `USHABTI_MODEL` unset, so the provider's
default model applies. The model is called only on a summons (a unit of work),
which the vigil (the monitoring loop) raises on isfet (something wrong now) or
an omen (something that will be wrong soon). A quiet cluster costs nothing.

The first tick raised one isfet and one omen against the spell's three
assertions. The same PromQL, run by hand, agreed: node memory was at
84 percent, which is over the omen threshold of 80, root disk at 73 percent,
and no deployment was missing replicas.

Release `0.1.0.dev2` added `GET /papyrus`, `GET /summons`, the structured log
feed, and the chart's ServiceMonitor. Prometheus now scrapes each ushabti's
`/metrics`.

## What the chart got wrong

Each of these became an issue:

- **The chart version never moved.** Only `appVersion` changed between
  releases, so Flux saw one chart across three tags and needed
  `reconcileStrategy: Revision` to pick up a new one (#17).
- **A missing Secret blocks the pod.** Every `secretKeyRef` is required, so a
  model key that is prepared but not yet synced holds the pod in
  `CreateContainerConfigError` (#18).
- **The default spell leaked into every install.** Helm merges maps, so a
  user's `spells` got the chart's `k3s-watcher` too, with its write implement,
  unless it was set to `null` (#19).
- **Images are amd64 only.** It did not block here, but it was the first thing
  the deployment had to check (#20).
- **The chart's read RBAC is wider than a Prometheus-only spell needs.** Its
  ClusterRole reads pods, logs, events, and workloads in every namespace. The
  deployment turned it off with `agent.rbac.create: false`. Turn it on in the
  same change that first adds a `kubernetes.*` read implement to the spell.

## Still open

- Check on the cluster that Papyrus survives a pod restart.
- Pin the chart by commit and the image by digest. Both the Git tag and the
  image tag can be moved.
- Writes stay off until the admission policy in #2 exists.

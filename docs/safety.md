# Safety

An ushabti (one agent instance) can be given tools that change real systems.
This page lists every rule that stands between a model's proposal and an
action, every default, and exactly how to loosen each one. The terms come from
the [glossary](glossary.md).

The short version: out of the box an ushabti changes nothing. It observes,
records what it would do, and stops there. Letting it act takes several
separate, deliberate changes, and each one is listed under
[Letting an ushabti act](#letting-an-ushabti-act).

## The weighing

The weighing is the safety gate every write implement must pass. An implement
is a tool an ushabti can use, and each one is either `read` or `write`. When a
model proposes an implement call, the call is weighed before anything happens.

The default weighing applies these rules in order, and the first one that
matches decides the verdict. The rules read two things: the spell (the
declarative definition of the ushabti), and whether the ushabti is halted
(stopped from acting by the kill switch). Each verdict is written to Papyrus
(the append-only audit log).

| # | When | Verdict | `rule` in Papyrus |
|---|---|---|---|
| 1 | The ushabti is halted. | `REJECT` | `halted` |
| 2 | The implement is not listed in the spell. | `REJECT` | `not_listed` |
| 3 | The implement is `read`. | `PASS` | `read` |
| 4 | The spell has `dry_run: true`. | `DRY_RUN` | `dry_run` |
| 5 | The implement or its kind is listed in `require_approval_for`, and an operator has not approved this call. | `NEEDS_APPROVAL` | `approval_required` |
| 6 | The write would exceed `max_actions_per_hour`. | `REJECT` | `rate_limited` |
| 7 | Otherwise. | `PASS` | `allowed` |

Every verdict carries a reason in plain language, and both are written to
Papyrus before the call runs.

The order matters. A halt beats everything, including reads. An unlisted
implement is rejected before its kind is even considered. A dry run beats
approval and the hourly limit, so while `dry_run` is true the other two settings
have no effect.

What each verdict does:

| Verdict | What happens |
|---|---|
| `PASS` | The implement runs. Its result or its failure is recorded. |
| `DRY_RUN` | The call is recorded and not run. A write implement that can say what it would send, such as the Kubernetes ones, adds it to the record as `would_send`, or `would_fail` with the reason it would be refused. |
| `NEEDS_APPROVAL` | The call is recorded and not run. It waits for an operator, listed at `GET /approvals`, and the summons (the unit of work) ends in the state `escalated`, visible at `GET /summons/{id}`. |
| `REJECT` | The call is recorded with the reason and not run. |

### Approving a call

A call that got `NEEDS_APPROVAL` waits for an operator to approve or deny it.
Both need the admin token.

```bash
curl http://127.0.0.1:8080/approvals -H "Authorization: Bearer $USHABTI_ADMIN_TOKEN"
ushabti approve <summons-id>              # every call of the summons that waits
ushabti deny <summons-id> --call <call-id>
```

The API is `POST /summons/{id}/approve` and `POST /summons/{id}/deny`, with an
optional body `{"call": "<call-id>"}`. An overseer takes the same requests and
passes each to the ushabti that holds the summons.

What an approval does, in order:

1. An `approval` entry is written to Papyrus: the summons, the call, the
   decision, who made it, and how long the call waited.
2. The exact call the model proposed, with the same arguments, is weighed
   again. The approval meets rule 5 and nothing else, so a halt, a
   `dry_run: true`, or the hourly limit still stops it. That verdict is written
   to Papyrus.
3. On `PASS`, the call runs once and its result is recorded.

The model is not asked again, so it cannot change the call between the
proposal and the approval.

Other rules:

- **A denial** is recorded and the call never runs.
- **A call is decided once.** A second approval or denial is refused with
  `409` and records nothing.
- **A halt refuses an approval** with `409`, and the call keeps waiting. A
  denial still works while halted.
- **An old call expires.** A call that waited longer than
  `spec.weighing.approval_window_minutes` (60 by default) is not run when
  approved; the approval is recorded with the decision `expired`. Ask for the
  action again with a new summons if it is still wanted.
- **Waiting calls survive a restart.** They are rebuilt from Papyrus at
  startup, along with their escalated summons and every decision already
  made, so a restart neither loses a waiting call nor runs a decided one
  again.
- Once no call of an escalated summons waits, the summons moves to `answered`.

### The guard behind the gate

The weighing is not the only check. Every implement inherits a `run` method
that refuses a write unless it is handed a `PASS` verdict naming that exact
implement. A caller that skipped the weighing, or a custom weighing that
returned the wrong verdict, hits that guard and the write does not happen. This
is what "no code path runs a write implement without a verdict" means in
practice, and a test proves it for every registered write implement.

The vigil (the monitoring loop) observes through read implements without a
verdict. The same guard means it cannot run a write that way.

## Defaults, and how to loosen each one

| Default | What it protects | How to loosen it |
|---|---|---|
| `dry_run: true` | No write implement ever runs. | Set `spec.weighing.dry_run: false` in the spell. |
| `require_approval_for: [write]` | Every write waits for an operator's approval, so none runs unattended even with `dry_run` off. | Set `spec.weighing.require_approval_for: []`, or list only the implements that should still need approval. |
| `max_actions_per_hour: 5` | At most 5 writes run in any one hour. | Raise `spec.weighing.max_actions_per_hour`. `0` allows none. |
| A spell can only use the implements it lists. | A model cannot reach for a tool the spell did not grant. | Add the implement's name to `spec.implements`. |
| Kubernetes RBAC is read-only. | The cluster refuses writes whatever the ushabti attempts. | Set `agent.rbac.allowWrite: true` in the Helm values and list the namespaces in `agent.rbac.writeNamespaces`. Write verbs are granted in those namespaces only, never cluster-wide, and the [admission policy](#the-admission-policy) narrows them further. |
| An ushabti may scale a deployment to between 1 and 10 replicas. | The admission policy refuses a scale to zero, which is an outage, and a runaway scale up. | Set `agent.rbac.scale.minReplicas` and `agent.rbac.scale.maxReplicas`. A minimum of `0` allows scaling a deployment to nothing. |
| No admin token is set, so summons, halt, and resume are disabled. | Nobody on the network can hand the ushabti work. | Set `USHABTI_ADMIN_TOKEN`, from a Secret. Callers must then present it. |
| The HTTP server binds to `127.0.0.1`. | Only the same host can reach it. | Set `USHABTI_HOST=0.0.0.0`. The container images do this. |
| The Helm NetworkPolicy allows no ingress to an ushabti. | Other pods cannot reach its API. | Add peers to `networkPolicy.ingressFrom`. In overseen mode the overseer (the optional orchestrator) is allowed already. |
| The container runs as a non-root user with a read-only root filesystem. | A compromised process cannot rewrite its own image. | Not configurable in the chart. Change the Deployment if you must. |
| Papyrus is kept on a PersistentVolumeClaim. | A rescheduled pod keeps its audit log and its halt state. | Set `agent.persistence.enabled: false` to use an `emptyDir`. Read [Halt](#halt) first. |

Each default is independent. Loosening one does not loosen another.

### What cannot be loosened

These are not settings.

- **Every write is weighed.** There is no flag that skips the weighing.
- **Papyrus is append-only.** The file is only ever opened for appending or for
  reading. Nothing rewrites, truncates, or deletes it.
- **There is no shell implement.** An ushabti cannot run arbitrary commands.
- **Secrets never live in a spell.** A key named like a secret may only hold an
  environment reference such as `${ANTHROPIC_API_KEY}`. A literal value is
  rejected when the spell is loaded.
- **Halt needs no model.** See below.

## Halt

Halt is the kill switch. A halted ushabti stops acting but keeps observing.

To halt one ushabti:

```bash
ushabti halt --url http://127.0.0.1:8080
# or
curl -X POST http://127.0.0.1:8080/halt -H "Authorization: Bearer $USHABTI_ADMIN_TOKEN"
```

To halt everything an overseer supervises, point the same command at the
overseer. It tells every ushabti, including ones it has
marked lost, and returns an error naming any it could not reach.

```bash
ushabti halt --url http://127.0.0.1:8081
```

What halt does:

- It takes effect immediately and makes no model call.
- Rule 1 of the weighing rejects every call from then on, reads included, so a
  summons already being answered cannot act.
- The vigil keeps ticking. Isfet (current drift from the desired state) and
  omens (predictions that it will drift soon) are still recorded, but they
  raise no summons and no model is called.
- A summons that arrives while halted waits in the queue.
- A halt does not recall a request already sent. A write that passed the
  weighing a moment before the halt still makes its one request. Each write
  implement sends a single request for this reason.

Halt survives a restart. The state is the last `halt` or `resume` line in
Papyrus, replayed at startup. The hourly action count is rebuilt the same way,
so a restart does not reset the limit either. Both depend on Papyrus outliving
the process: with `agent.persistence.enabled: false`, a rescheduled pod starts
with an empty log and is no longer halted.

To resume:

```bash
ushabti resume --url http://127.0.0.1:8080
```

Resume is per ushabti on purpose. An overseer fans out halt but not resume, so
bringing the workforce (everything deployed) back is something you do one
ushabti at a time.

The halt endpoints need the admin token, like every endpoint that makes an
ushabti do something. If no token is set they are disabled, and the only way to
stop an ushabti is to stop its process.

## The admin token

`USHABTI_ADMIN_TOKEN` is one shared bearer token. Only `/healthz` and
`/metrics` answer without it.

- An operator presents it to submit a summons, to halt, and to resume.
- An ushabti presents it to register with an overseer.
- An overseer presents it to route a summons to an ushabti and to fan out a halt.

Registration is guarded for a reason: the overseer sends the token to whatever
URL an ushabti registered, so that URL must come from a peer that already holds
the token.

Guarding summons is stricter than it may look necessary. A summons puts the
caller's words in front of the model, and once `dry_run` is off those words can
lead to a write. An open summons endpoint would let anyone who can reach the
port steer the ushabti.

Supply the token from the environment or from a Kubernetes Secret. Never write
it into a file in the repository.

## Papyrus

Each line of Papyrus has a timestamp, the name of the ushabti, the event, a
payload, and the verdict when there was one.

The spell sets where it is written, under `spec.papyrus.path`.
`USHABTI_PAPYRUS_PATH` overrides that and is never second-guessed: if it cannot
be written, the ushabti refuses to start. If the spell's own path cannot be
written, which is normal for a path such as `/var/lib/ushabti` on a
workstation, the ushabti falls back to
`~/.local/state/ushabti/<spell>/papyrus.jsonl` and logs a warning naming both
paths. In a container with a read-only root filesystem that fallback is not
writable either, so the ushabti stops instead of running without an audit log.

## Letting an ushabti act

Each of these is a separate decision. An ushabti acts only when all of them
have been made.

1. List the write implement under `spec.implements`.
2. Set `spec.weighing.dry_run: false`.
3. Decide whether each write needs an operator's approval. While the implement,
   or `write`, is listed in `spec.weighing.require_approval_for`, every call
   waits for [an approval](#approving-a-call). Remove both to let it run
   unattended.
4. Check that `spec.weighing.max_actions_per_hour` is what you want.
5. On Kubernetes, set `agent.rbac.allowWrite: true` and list the namespaces it
   may change in `agent.rbac.writeNamespaces`. Check `agent.rbac.scale`. The
   cluster must be Kubernetes 1.30 or newer for the
   [admission policy](#the-admission-policy).
   On Proxmox, list the machines it may start in the field's `vmids`, and give
   its API token `VM.PowerMgmt` on those machines only. See
   [The Proxmox write](#the-proxmox-write).
6. Make sure Papyrus is on persistent storage, so a halt survives a restart.
7. Set an admin token, so the ushabti can be halted.

Before step 2, run with `dry_run: true` for a while and read Papyrus. Every
`DRY_RUN` verdict is something the ushabti would have done, and for the
Kubernetes writes its `would_send` is the exact patch:

```json
{"event": "verdict", "verdict": "DRY_RUN", "payload": {
  "implement": "kubernetes.scale_deployment",
  "arguments": {"namespace": "default", "name": "web", "replicas": 3},
  "would_send": {"namespace": "default", "name": "web",
    "content_type": "application/merge-patch+json",
    "patch": {"spec": {"replicas": 3}}}}}
```

## The Kubernetes writes

`kubernetes.restart_deployment` and `kubernetes.scale_deployment` change as
little as they can, so that each patch is one the admission policy admits.

- A restart sends a merge patch that sets one key, the pod template's
  `kubectl.kubernetes.io/restartedAt` annotation, to the current time.
- A scale sends a merge patch of `spec.replicas` to the `deployments/scale`
  subresource, never to the deployment itself.
- Both name `ushabti` as their field manager, so `managedFields` shows which
  changes were the ushabti's.
- Both refuse, before they open a connection, a namespace the field does not
  list. A scale also refuses a count outside the field's `min_replicas` and
  `max_replicas`, 1 and 10 unless the spell says otherwise. These bounds are
  the spell's. The chart's `agent.rbac.scale` bounds are the cluster's, and
  hold even if the agent is wrong. Keep the spell's within the chart's.

The agent does not know `agent.rbac.writeNamespaces`. A namespace the field
lists but the chart does not grant is refused by RBAC, and the refusal is
recorded as a failed action.

## The Proxmox write

`proxmox.start_vm` starts one stopped QEMU virtual machine and does nothing
else.

- It refuses, before it opens a connection, a node the field does not list in
  `nodes` and a machine the field does not list in `vmids`. A field with no
  `vmids` starts nothing, so a machine stopped on purpose stays stopped unless
  the spell names it. The read implements see every machine on the field's
  nodes.
- It sends one request, the start, and reads nothing first. Proxmox refuses a
  machine that is already running, and a template, and the refusal is
  recorded.
- Its dry run records the request it would send, such as
  `POST /nodes/pve-node-1/qemu/101/status/start`, as `would_send`.
- It authenticates with an API token, never a password. `token_id` and
  `token_secret` must be environment references, and no error message echoes
  the secret. Certificates are always checked, against `ca_file` when it is
  set and against the CA bundle of the `requests` library (certifi) when it is
  not. There is no switch to turn the check off.
- Which of the two to use depends on the certificate the API serves. With the
  certificate the cluster's own CA signs, the default, set `ca_file` to a copy
  of `/etc/pve/pve-root-ca.pem`. With a public one, such as a Let's Encrypt
  certificate that the Proxmox ACME client or Tailscale issued, leave
  `ca_file` out and set `endpoint` to the host name that certificate names.
  This prints both the issuer and the names:
  `openssl s_client -connect <host>:8006 </dev/null 2>/dev/null | openssl x509 -noout -issuer -ext subjectAltName`.
  A certificate error says which of the two is wrong, without naming the host.

Proxmox has its own permission check, and it holds even if the agent is wrong.
Give the token the least it needs. As the Proxmox API viewer describes them, the
reads need `Sys.Audit` on the nodes, `VM.Audit` on the machines, and
`Datastore.Audit` on the storages: the built-in `PVEAuditor` role covers them.
A start also needs `VM.PowerMgmt` on the machine. Grant that on `/vms/<vmid>`
for each machine in `vmids`, not on `/vms` as a whole. A token with privilege
separation, the default, has only the permissions granted to the token itself.

## The admission policy

Kubernetes RBAC cannot grant "restart only". A restart is a patch to a
deployment's pod template, and the `patch` verb lets its holder change any
part of a deployment: the image, the command, the environment, the volumes.
The weighing decides which implement may run. It does not see what the API
call changes. So the cluster has its own check.

With `agent.rbac.allowWrite: true`, the chart installs two
ValidatingAdmissionPolicies (the API server's built-in admission rules) and
their bindings. They need Kubernetes 1.30 or newer. On an older cluster the
install fails, because the API server does not know the kind, and no write
verb is granted.

- **`<release>-restart-only`** matches deployments. A request from the
  ushabti's ServiceAccount is refused unless the only change is the
  `kubectl.kubernetes.io/restartedAt` annotation on the pod template, the one
  `kubectl rollout restart` sets. Every other key of the spec, the pod
  template, and the deployment's own metadata is compared with what was there
  before, so a field a later Kubernetes adds is covered too. A create or a
  delete is refused outright.
- **`<release>-scale-bounds`** matches the `deployments/scale` subresource. A
  scale from the ushabti is refused unless the replica count is within
  `agent.rbac.scale.minReplicas` and `agent.rbac.scale.maxReplicas`, 1 and 10
  by default. Changing `spec.replicas` on the deployment itself is a change
  other than a restart, so it is refused by the first policy.

Both policies match the ushabti's ServiceAccount by name, in every namespace,
so they still hold if the Role is ever widened. They render whenever
`agent.rbac.allowWrite` is true, also with `agent.rbac.create: false`, so write
access you grant outside the chart is limited the same way. The deployment
check also covers `managedFields`: a request may not erase or rewrite another
field manager's entry, except to take over the restart annotation. They match no other user and
no controller: the Deployment controller, Flux, and people with their own
access are not affected. Both fail closed: if the API server cannot evaluate a
policy, the request is refused.

Turn writes on while every spell is still on `dry_run: true`. Helm creates the
Role before the policies, and the API server takes a few seconds to enforce a
new policy. In that window, and if an upgrade fails after the Role is created
and before the policies are, RBAC alone guards the deployments. With
`dry_run: true` the weighing lets no write run, so the window does not matter.
Check that both policies exist before you set `dry_run: false`:

```bash
kubectl get validatingadmissionpolicies,validatingadmissionpolicybindings \
  --selector app.kubernetes.io/instance=<release>
```

`scripts/check_admission_policy.sh` applies the policies to a disposable
cluster and checks, as the ushabti's ServiceAccount, that a restart and a
scale within bounds are admitted and that a new image, a new environment
variable, a new command, a pod template label, a deployment label, a finalizer,
an erased `managedFields`, a paused rollout, and a scale out of bounds are
refused. CI runs it on kind
for Kubernetes 1.30 and 1.34.

## What this does not protect against

- **A model steered by what it reads.** Observations and implement results go
  into the model's context. A hostile log line or resource name could try to
  steer it. The weighing limits the damage to the implements the spell lists,
  at the rate the spell allows, but it does not judge whether an allowed
  action is wise. Approval is the control for that: keep the write in
  `require_approval_for`, and read the call and its arguments before you
  approve it.
- **A holder of the admin token.** The token is shared and all-powerful within
  a workforce. Anyone who has it can submit a summons.
- **A hostile spell.** The person who writes the spell decides what the ushabti
  may do. Review spells the way you review code.
- **Restarts and scales that are allowed but unwise.** The admission policy
  limits what kind of change an ushabti makes, not how often or to which
  deployment. A restart loop within the namespaces you list is still possible
  up to `max_actions_per_hour`. The same holds for starting a Proxmox machine
  that the field lists.

Report a vulnerability as described in [SECURITY.md](../SECURITY.md).

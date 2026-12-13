#!/usr/bin/env bash
# Prove the chart's admission policies against a live API server.
#
# Renders the chart with ci/allow-write-values.yaml, applies the ServiceAccount,
# the RBAC and the admission policies, then acts as the ushabti's
# ServiceAccount (by impersonation) and checks what the cluster admits.
#
# Needs kubectl pointed at a disposable cluster, Kubernetes 1.30 or newer, as a
# user who may impersonate ServiceAccounts. CI runs it against kind. Never point
# it at a cluster you care about: it creates and deletes namespaces.
#
# Usage: scripts/check_admission_policy.sh
set -euo pipefail

CHART="deploy/helm/ushabti"
RELEASE="ushabti"
# A suffix keeps a rerun clear of namespaces still being deleted.
SUFFIX="$(date +%s)"
AGENT_NS="ushabti-policy-check-${SUFFIX}"
WRITE_NS="default"
OTHER_NS="ushabti-policy-other-${SUFFIX}"
SA="system:serviceaccount:${AGENT_NS}:${RELEASE}"
DEPLOYMENT="web"

failures=0

created_monitoring=false
RENDERED="$(mktemp)"

# Deletes exactly what this run created: the rendered manifests, which name
# their own namespaces, and the test deployment. A finalizer a failed check
# left behind is removed first, so the delete does not wait on it.
cleanup() {
  kubectl patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
    --patch '{"metadata":{"finalizers":null}}' >/dev/null 2>&1 || true
  kubectl delete deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --ignore-not-found --wait=false >/dev/null
  if [[ -s "$RENDERED" ]]; then
    kubectl delete --filename "$RENDERED" --ignore-not-found --wait=false >/dev/null
  fi
  rm -f "$RENDERED"
  if [[ "$created_monitoring" == true ]]; then
    kubectl delete namespace monitoring --ignore-not-found --wait=false >/dev/null
  fi
  kubectl delete namespace "$AGENT_NS" "$OTHER_NS" --ignore-not-found --wait=false >/dev/null
}
trap cleanup EXIT

as_ushabti() {
  kubectl --as "$SA" "$@"
}

# expect_admitted DESCRIPTION COMMAND...
expect_admitted() {
  local description="$1"
  shift
  local output
  if output="$("$@" 2>&1)"; then
    echo "ok: admitted: ${description}"
  else
    echo "FAIL: refused, should be admitted: ${description}"
    echo "  ${output}"
    failures=$((failures + 1))
  fi
}

# expect_refused DESCRIPTION COMMAND...
# The refusal must come from the admission policy, not from RBAC.
expect_refused() {
  local description="$1"
  shift
  local output
  if output="$("$@" 2>&1)"; then
    echo "FAIL: admitted, should be refused: ${description}"
    failures=$((failures + 1))
  elif grep -q "ValidatingAdmissionPolicy" <<<"$output"; then
    echo "ok: refused by the policy: ${description}"
  else
    echo "FAIL: refused, but not by the admission policy: ${description}"
    echo "  ${output}"
    failures=$((failures + 1))
  fi
}

replicas() {
  kubectl get deployment "$DEPLOYMENT" --namespace "$1" --output jsonpath='{.spec.replicas}'
}

kubectl create namespace "$AGENT_NS"
kubectl create namespace "$OTHER_NS"
# The test values grant writes in "monitoring" too, so the Role needs it.
if ! kubectl get namespace monitoring >/dev/null 2>&1; then
  kubectl create namespace monitoring
  created_monitoring=true
fi

render() {
  helm template "$RELEASE" "$CHART" \
    --namespace "$AGENT_NS" \
    --values "${CHART}/ci/allow-write-values.yaml" \
    "$@"
}

# The ServiceAccount carries no namespace of its own, so it is applied into the
# agent's namespace. The RBAC and the policies name theirs.
render --show-only templates/serviceaccount.yaml |
  kubectl apply --namespace "$AGENT_NS" --filename -
render --show-only templates/rbac.yaml --show-only templates/admission-policy.yaml >"$RENDERED"
kubectl apply --filename "$RENDERED"
kubectl get serviceaccount "$RELEASE" --namespace "$AGENT_NS" >/dev/null

for ns in "$WRITE_NS" "$OTHER_NS"; do
  kubectl create deployment "$DEPLOYMENT" --namespace "$ns" \
    --image registry.example.invalid/web:1.0 --replicas 2
done
# An administrator sets the restart annotation first, so the ushabti's restarts
# take it over from another field manager. A fixed time in the past, because
# kubectl refuses two rollout restarts within one second.
kubectl patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"spec":{"template":{"metadata":{"annotations":{"kubectl.kubernetes.io/restartedAt":"2025-12-31T00:00:00Z"}}}}}'

# A new policy takes a moment to reach the admission plugin. Wait until it
# refuses something it must refuse before trusting any result.
echo "waiting for the policies to be enforced"
for _ in $(seq 1 60); do
  if ! output="$(as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" \
    --dry-run=server --type merge --patch '{"metadata":{"labels":{"probe":"1"}}}' 2>&1)" &&
    grep -q "ValidatingAdmissionPolicy" <<<"$output"; then
    break
  fi
  sleep 2
done

echo "--- the ushabti's ServiceAccount"
expect_admitted "rollout restart" \
  as_ushabti rollout restart deployment "$DEPLOYMENT" --namespace "$WRITE_NS"
expect_admitted "a second restart, changing the annotation's value" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"spec":{"template":{"metadata":{"annotations":{"kubectl.kubernetes.io/restartedAt":"2026-01-01T00:00:00Z"}}}}}'
expect_refused "a new image" \
  as_ushabti set image deployment "$DEPLOYMENT" --namespace "$WRITE_NS" web=registry.example.invalid/evil:1.0
expect_refused "a new environment variable" \
  as_ushabti set env deployment "$DEPLOYMENT" --namespace "$WRITE_NS" EVIL=1
expect_refused "a new command" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type json \
  --patch '[{"op":"add","path":"/spec/template/spec/containers/0/command","value":["sh","-c","true"]}]'
expect_refused "a restart that also changes the image" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type json \
  --patch '[{"op":"add","path":"/spec/template/metadata/annotations/kubectl.kubernetes.io~1restartedAt","value":"x"},{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"registry.example.invalid/evil:1.0"}]'
expect_refused "another pod template annotation" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"spec":{"template":{"metadata":{"annotations":{"evil":"1"}}}}}'
expect_refused "a pod template label" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"spec":{"template":{"metadata":{"labels":{"evil":"1"}}}}}'
expect_refused "replicas on the deployment itself" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"spec":{"replicas":3}}'
expect_refused "the update strategy" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}'
expect_refused "pausing the rollout" \
  as_ushabti rollout pause deployment "$DEPLOYMENT" --namespace "$WRITE_NS"
expect_refused "a label on the deployment" \
  as_ushabti label deployment "$DEPLOYMENT" --namespace "$WRITE_NS" evil=1
expect_refused "an annotation on the deployment" \
  as_ushabti annotate deployment "$DEPLOYMENT" --namespace "$WRITE_NS" evil=1
expect_refused "erasing managedFields" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"metadata":{"managedFields":[{}]}}'
# The entry kubectl create wrote, renamed to look like someone else's.
read -r -a managers <<<"$(kubectl get deployment "$DEPLOYMENT" --namespace "$WRITE_NS" \
  --show-managed-fields --output jsonpath='{.metadata.managedFields[*].manager}')"
create_entry=""
for i in "${!managers[@]}"; do
  if [[ "${managers[$i]}" == "kubectl-create" ]]; then
    create_entry="$i"
  fi
done
expect_refused "rewriting another manager's managedFields entry" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type json \
  --patch "[{\"op\":\"replace\",\"path\":\"/metadata/managedFields/${create_entry:-0}/manager\",\"value\":\"someone-else\"}]"
expect_refused "a finalizer on the deployment" \
  as_ushabti patch deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --type merge \
  --patch '{"metadata":{"finalizers":["example.invalid/hold"]}}'

expect_admitted "kubectl scale to 3, through deployments/scale" \
  as_ushabti scale deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --replicas 3
if [[ "$(replicas "$WRITE_NS")" != "3" ]]; then
  echo "FAIL: the deployment does not have 3 replicas after the scale"
  failures=$((failures + 1))
fi
expect_admitted "kubectl scale to the upper bound, 10" \
  as_ushabti scale deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --replicas 10
expect_admitted "kubectl scale to the lower bound, 1" \
  as_ushabti scale deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --replicas 1
expect_refused "scale to 0, below agent.rbac.scale.minReplicas" \
  as_ushabti scale deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --replicas 0
expect_refused "scale to 11, above agent.rbac.scale.maxReplicas" \
  as_ushabti scale deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --replicas 11

echo "--- everyone else"
expect_admitted "an administrator changes the image" \
  kubectl set image deployment "$DEPLOYMENT" --namespace "$WRITE_NS" web=registry.example.invalid/web:2.0
expect_admitted "an administrator scales to 0" \
  kubectl scale deployment "$DEPLOYMENT" --namespace "$WRITE_NS" --replicas 0
expect_admitted "an administrator labels the deployment" \
  kubectl label deployment "$DEPLOYMENT" --namespace "$WRITE_NS" owner=admin
expect_admitted "another ServiceAccount's request is not matched (dry run)" \
  kubectl --as "system:serviceaccount:${AGENT_NS}:default" --as-group system:masters \
  set image deployment "$DEPLOYMENT" --namespace "$OTHER_NS" web=registry.example.invalid/web:2.0 --dry-run=server

echo "--- outside writeNamespaces, RBAC still refuses first"
if output="$(as_ushabti rollout restart deployment "$DEPLOYMENT" --namespace "$OTHER_NS" 2>&1)"; then
  echo "FAIL: the ushabti restarted a deployment in a namespace it was not granted"
  failures=$((failures + 1))
elif grep -q "forbidden" <<<"$output"; then
  echo "ok: refused by RBAC: a restart in ${OTHER_NS}"
else
  echo "FAIL: unexpected error for a restart in ${OTHER_NS}: ${output}"
  failures=$((failures + 1))
fi

if ((failures > 0)); then
  echo "${failures} check(s) failed"
  exit 1
fi
echo "every check passed"

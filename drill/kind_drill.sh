#!/usr/bin/env bash
# The Kubernetes version of the drill, on a local three-zone kind cluster.
# Needs: docker, kind, kubectl, and about 15 GB of free disk.
# Takes about five minutes.
#
#   ./drill/kind_drill.sh          run the drill
#   ./drill/kind_drill.sh down     delete the cluster
set -euo pipefail

CLUSTER=ha-lab
CNPG_VERSION=${CNPG_VERSION:-1.24.1}
CNPG_BRANCH=release-${CNPG_VERSION%.*}
# Pinned: operator 1.24 supports Kubernetes up to 1.31. Without a pin, kind
# uses its newest node image and the operator fails to start.
NODE_IMAGE=${NODE_IMAGE:-kindest/node:v1.31.0}
NS=app
cd "$(dirname "$0")/.."

if [[ "${1:-}" == "down" ]]; then
  kind delete cluster --name "$CLUSTER"
  exit 0
fi

sink_stats() {
  kubectl -n "$NS" exec deploy/push-sink -- python -c \
    "import urllib.request; print(urllib.request.urlopen('http://localhost:8080/stats').read().decode())"
}
sends() { sink_stats | python3 -c "import json,sys; print(json.load(sys.stdin)['sends'])"; }
wait_sends() { until [[ "$(sends)" -ge "$1" ]]; do sleep 1; done; }

echo "== cluster: one control plane, three workers in three zones"
kind get clusters | grep -qx "$CLUSTER" || kind create cluster --name "$CLUSTER" --image "$NODE_IMAGE" --config k8s/local/kind-config.yaml

echo "== CloudNativePG operator $CNPG_VERSION"
kubectl apply --server-side -f \
  "https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/${CNPG_BRANCH}/releases/cnpg-${CNPG_VERSION}.yaml"
kubectl -n cnpg-system rollout status deploy/cnpg-controller-manager --timeout=180s

echo "== worker image"
docker build -q -t push-worker:lab push-worker
kind load docker-image push-worker:lab --name "$CLUSTER"

echo "== three-instance PostgreSQL with a synchronous replica, and PgBouncer"
kubectl apply -f k8s/namespaces.yaml
kubectl apply -f k8s/postgres/cluster.yaml
kubectl -n "$NS" wait cluster/pg --for=condition=Ready --timeout=600s
kubectl apply -f k8s/postgres/pooler.yaml
kubectl -n "$NS" rollout status deploy/pg-pooler-rw --timeout=180s

echo "== seed 20000 notifications, start the sink and three workers"
kubectl apply -f k8s/push/sink.yaml
kubectl -n "$NS" rollout status deploy/push-sink --timeout=120s
kubectl -n "$NS" delete job seed --ignore-not-found
kubectl apply -f k8s/local/seed-job.yaml
kubectl -n "$NS" wait job/seed --for=condition=Complete --timeout=180s
kubectl apply -f k8s/push/worker.yaml
kubectl -n "$NS" rollout status deploy/push-worker --timeout=120s

echo "== failure 1: kill one worker without a grace period"
wait_sends 5000
victim=$(kubectl -n "$NS" get pod -l app=push-worker -o name | head -1)
kubectl -n "$NS" delete "$victim" --grace-period=0 --force

echo "== failure 2: kill the PostgreSQL primary without a grace period"
wait_sends 10000
primary=$(kubectl -n "$NS" get cluster pg -o jsonpath='{.status.currentPrimary}')
t0=$(date +%s)
kubectl -n "$NS" delete pod "$primary" --grace-period=0 --force
until new=$(kubectl -n "$NS" get cluster pg -o jsonpath='{.status.currentPrimary}') \
      && [[ -n "$new" && "$new" != "$primary" ]]; do sleep 1; done
echo "   primary moved $primary -> $new in $(( $(date +%s) - t0 ))s (detection included)"

echo "== drain"
wait_sends 20000
sleep 15   # let a reaped batch finish, if there was one
echo "== result"
sink_stats
kubectl -n "$NS" exec "$new" -c postgres -- psql -U postgres app -Atc \
  "SELECT 'rows not sent: ' || count(*) FROM notifications WHERE status <> 'sent'"
echo "Pass: distinct = 20000 and rows not sent = 0. repeat_sends carry the same collapse key."

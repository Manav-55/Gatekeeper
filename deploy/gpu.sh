#!/usr/bin/env bash
# Start or stop self-hosted Qwen on the GPU node group.   ./deploy/gpu.sh up | down | status
#   AWS_REGION is required; CLUSTER_NAME defaults to gatekeeper.
# `down` matters: a running g5.xlarge bills every hour (roughly $1 on-demand) until you scale the group back to zero.
set -euo pipefail

REGION="${AWS_REGION:?set AWS_REGION}"
CLUSTER="${CLUSTER_NAME:-gatekeeper}"
NS=gatekeeper
ACTION="${1:-status}"

scale_group() {
  aws eks update-nodegroup-config --cluster-name "$CLUSTER" --nodegroup-name gpu --region "$REGION" \
    --scaling-config "minSize=0,maxSize=1,desiredSize=$1" >/dev/null
}

case "$ACTION" in
  up)
    echo "scaling the GPU node group to 1 (spot capacity can take a few minutes, or be unavailable)"
    scale_group 1
    echo "waiting for a GPU node to join..."
    for _ in $(seq 1 60); do
      if kubectl get nodes -l workload=gpu --no-headers 2>/dev/null | grep -q " Ready"; then break; fi
      sleep 10
    done
    kubectl get nodes -l workload=gpu
    kubectl -n "$NS" scale deploy/vllm --replicas=1
    echo "vLLM is downloading ~15 GB of weights; this takes 5-15 minutes. Waiting (Ctrl+C is safe; it keeps going)..."
    kubectl -n "$NS" rollout status deploy/vllm --timeout=1500s
    echo "vLLM ready. The gateway's breaker closes on its next probe (about 15 s)."
    ;;
  down)
    kubectl -n "$NS" scale deploy/vllm --replicas=0
    scale_group 0
    echo "GPU node group scaled to 0. Verify in a few minutes: kubectl get nodes -l workload=gpu"
    ;;
  status)
    aws eks describe-nodegroup --cluster-name "$CLUSTER" --nodegroup-name gpu --region "$REGION" \
      --query 'nodegroup.{desired:scalingConfig.desiredSize,status:status}' --output table
    kubectl get nodes -l workload=gpu || true
    kubectl -n "$NS" get deploy/vllm
    ;;
  *) echo "usage: $0 up|down|status" >&2; exit 1 ;;
esac

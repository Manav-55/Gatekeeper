#!/usr/bin/env bash
# Step 1 of tearing everything down. Removes the workloads and, crucially, the ALB that the cluster's Ingress created.
# CloudFormation does not know about that load balancer; if it is still there when you destroy the VPC, `cdk destroy` hangs
# on the subnets. After this script finishes, run `cdk destroy --all` from infra/.
#   AWS_REGION is required; CLUSTER_NAME defaults to gatekeeper.
set -euo pipefail

REGION="${AWS_REGION:?set AWS_REGION}"
CLUSTER="${CLUSTER_NAME:-gatekeeper}"
aws eks update-kubeconfig --name "$CLUSTER" --region "$REGION" >/dev/null

# stop any GPU spend first
kubectl -n gatekeeper scale deploy/vllm --replicas=0 2>/dev/null || true
aws eks update-nodegroup-config --cluster-name "$CLUSTER" --nodegroup-name gpu --region "$REGION" \
  --scaling-config minSize=0,maxSize=1,desiredSize=0 >/dev/null 2>&1 || true

echo "deleting the Ingress (this removes the ALB)..."
kubectl -n gatekeeper delete ingress gatekeeper --ignore-not-found --wait=true

echo "waiting for the load balancer to disappear..."
for _ in $(seq 1 40); do
  LEFT="$(aws elbv2 describe-load-balancers --region "$REGION" \
    --query "LoadBalancers[?contains(LoadBalancerName, 'k8s-gatekeep')].LoadBalancerArn" --output text 2>/dev/null || true)"
  [ -z "$LEFT" ] && break
  sleep 10
done
if [ -n "${LEFT:-}" ]; then
  echo "WARNING: a load balancer is still present: $LEFT" >&2
  echo "Check EC2 -> Load Balancers; delete it by hand before cdk destroy." >&2
  exit 1
fi

echo "deleting the app namespace (workloads, services, secrets synced into the cluster)..."
kubectl delete namespace gatekeeper --ignore-not-found --wait=true --timeout=300s || true

echo "done. Now: cd infra && cdk destroy --all"

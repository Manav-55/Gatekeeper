#!/usr/bin/env bash
# Deploy the workloads to the EKS cluster created by infra/ (CDK).
#
#   HTTP, restricted to your IP (private demo):
#     AWS_REGION=us-east-1 OVERLAY=http ALLOWED_CIDR=203.0.113.7/32 ./deploy/apply.sh
#   HTTPS on your domain (needs an ACM certificate in the same region):
#     AWS_REGION=us-east-1 OVERLAY=https CERT_ARN=arn:aws:acm:... PUBLIC_HOSTNAME=gatekeeper.example.com ./deploy/apply.sh
#
# Optional: CLUSTER_NAME (default gatekeeper), IMAGE_TAG (default latest), ALLOWED_CIDR for https (default 0.0.0.0/0).
# Needs: aws CLI (logged in), kubectl >= 1.27. Run from Git Bash / WSL / Linux / macOS.
# Order matters: secret -> database migration -> workloads.
set -euo pipefail
cd "$(dirname "$0")/k8s"

REGION="${AWS_REGION:?set AWS_REGION}"
CLUSTER="${CLUSTER_NAME:-gatekeeper}"
TAG="${IMAGE_TAG:-latest}"
OVERLAY="${OVERLAY:-http}"
NS=gatekeeper

case "$OVERLAY" in
  http)
    : "${ALLOWED_CIDR:?set ALLOWED_CIDR to your public IP as x.x.x.x/32 (the http overlay has no TLS; do not open it to the world)}"
    if [ "$ALLOWED_CIDR" = "0.0.0.0/0" ]; then echo "refusing 0.0.0.0/0 on plain HTTP: use OVERLAY=https" >&2; exit 1; fi
    PUBLIC_HOSTNAME="${PUBLIC_HOSTNAME:-unused}"; CERT_ARN="${CERT_ARN:-unused}" ;;
  https)
    : "${CERT_ARN:?set CERT_ARN (ACM certificate ARN in $REGION)}"
    : "${PUBLIC_HOSTNAME:?set PUBLIC_HOSTNAME (the DNS name on the certificate)}"
    ALLOWED_CIDR="${ALLOWED_CIDR:-0.0.0.0/0}" ;;
  *) echo "OVERLAY must be http or https" >&2; exit 1 ;;
esac

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
REGISTRY="${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com"
aws eks update-kubeconfig --name "$CLUSTER" --region "$REGION" >/dev/null
echo "cluster: $CLUSTER ($REGION)   registry: $REGISTRY   tag: $TAG   overlay: $OVERLAY"

render() {   # kustomize (built into kubectl) + fill in the per-account placeholders
  kubectl kustomize --load-restrictor=LoadRestrictionsNone "$1" | sed \
    -e "s#__REGISTRY__#${REGISTRY}#g" \
    -e "s#__IMAGE_TAG__#${TAG}#g" \
    -e "s#__AWS_REGION__#${REGION}#g" \
    -e "s#__ALLOWED_CIDR__#${ALLOWED_CIDR}#g" \
    -e "s#__CERT_ARN__#${CERT_ARN}#g" \
    -e "s#__PUBLIC_HOSTNAME__#${PUBLIC_HOSTNAME}#g"
}

echo "==> 1/4 secret store and ExternalSecret"
render secrets | kubectl apply -f -
# the namespace is created by CDK; wait for External Secrets to build the Secret from Secrets Manager
kubectl -n "$NS" wait --for=condition=Ready externalsecret/gatekeeper-env --timeout=180s

echo "==> 2/4 database migration (schema, RLS policies, app role)"
kubectl -n "$NS" delete job gatekeeper-migrate --ignore-not-found
render migrate | kubectl apply -f -
if ! kubectl -n "$NS" wait --for=condition=complete job/gatekeeper-migrate --timeout=300s; then
  echo "migration failed; logs:" >&2
  kubectl -n "$NS" logs job/gatekeeper-migrate --tail=50 >&2 || true
  exit 1
fi
kubectl -n "$NS" logs job/gatekeeper-migrate --tail=5

echo "==> 3/4 workloads"
render "app/overlays/${OVERLAY}" | kubectl apply -f -

echo "==> 4/4 waiting for rollouts"
kubectl -n "$NS" rollout status deploy/gateway --timeout=300s
kubectl -n "$NS" rollout status deploy/dashboard --timeout=300s
kubectl -n "$NS" rollout status deploy/mock-llm --timeout=120s

echo
echo "Load balancer (takes 2-3 minutes to provision on the first deploy):"
for _ in $(seq 1 30); do
  HOST="$(kubectl -n "$NS" get ingress gatekeeper -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)"
  [ -n "$HOST" ] && break
  sleep 10
done
echo "  ${HOST:-<not ready yet: kubectl -n $NS get ingress gatekeeper>}"
echo "vLLM is scaled to 0 (no GPU cost). Start it with: ./deploy/gpu.sh up"

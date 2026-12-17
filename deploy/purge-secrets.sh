#!/usr/bin/env bash
# Run AFTER `cdk destroy --all`. Secrets Manager keeps deleted secrets for 30 days by default and reserves their names, so
# the next `cdk deploy` would fail with "secret ... is scheduled for deletion". This removes them for good.
#   AWS_REGION is required. Review the list it prints; it only touches the six secrets this project creates.
set -euo pipefail
REGION="${AWS_REGION:?set AWS_REGION}"

for name in gatekeeper/admin-token gatekeeper/app-db-password gatekeeper/vllm-api-key \
            gatekeeper/dashboard-password gatekeeper/infra gatekeeper/rds-master; do
  if aws secretsmanager describe-secret --secret-id "$name" --region "$REGION" >/dev/null 2>&1; then
    aws secretsmanager delete-secret --secret-id "$name" --region "$REGION" --force-delete-without-recovery >/dev/null
    echo "purged $name"
  else
    echo "not found (already gone): $name"
  fi
done

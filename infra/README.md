# Gatekeeper on AWS (CDK, Python)

```
gatekeeper-network   VPC: 2 AZs, 1 NAT, public / private / isolated subnets, S3 gateway endpoint
gatekeeper-cluster   EKS 1.33, general nodes, GPU nodes (scaled to 0), metrics-server, External Secrets,
                     AWS Load Balancer Controller, NVIDIA device plugin, IRSA roles, 3 ECR repos,
                     GitHub OIDC deploy role (optional)
gatekeeper-data      RDS Postgres 16 (pgvector), ElastiCache Redis, Secrets Manager secrets
gatekeeper-budget    optional: email alerts on the account's monthly AWS spend
```

What runs *on* the cluster (gateway, dashboard, vLLM, mock model, Jaeger, ingress) is plain Kubernetes YAML in
[`../deploy/k8s`](../deploy/k8s), applied by [`../deploy/apply.sh`](../deploy/apply.sh) or the `deploy` workflow.
CDK owns infrastructure and the things pods need from AWS (IAM roles, secrets, repositories); kustomize owns the workloads.

## Context options

Pass with `-c key=value` or put in `cdk.json` / `cdk.context.json`.

| Key | Default | Meaning |
|---|---|---|
| `admin_principal_arn` | **required** | IAM role/user that gets cluster-admin (the identity running `cdk deploy` is a CloudFormation role, not you) |
| `region` | `us-east-1` | Where everything is created. Nova is available in `us-east-1`; keep the `us.` inference-profile ids in `config/models.aws.yaml` consistent with it |
| `github_repo` | none | `owner/repo`: creates the keyless deploy role for the `deploy` workflow (trusts only `main` of that repo) |
| `github_oidc_provider_arn` | none | Reuse an existing GitHub OIDC provider. An account can have only one for `token.actions.githubusercontent.com` (ShipSafe's bootstrap may have created it) |
| `gpu_capacity` | `SPOT` | `SPOT` or `ON_DEMAND` for the g5.xlarge group |
| `general_nodes` | `2` | t3.medium nodes |
| `db_instance` | `t4g.small` | RDS instance class (without the `db.` prefix) |
| `alert_email`, `budget_usd` | none, 20 | Creates the budget stack when `alert_email` is set |

## Commands

```bash
cd infra
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest -q                                              # synth-only tests, no AWS calls
npm install -g aws-cdk                                 # the CDK CLI
cdk synth -c admin_principal_arn=arn:aws:iam::<acct>:role/<role>
```

Deployment requires AWS credentials. Review the target account, Region and `cdk diff` before provisioning any resources.

## Design notes and trade-offs

* **Stack order avoids a cycle.** Data depends on cluster (to open RDS/Redis to the cluster security group); the cluster never needs
  database endpoints because pods read them from Secrets Manager through External Secrets.
* **No long-lived credentials.** Pods get Bedrock access through IRSA; CI gets AWS access through GitHub OIDC; database passwords are generated
  by Secrets Manager and only ever travel Secrets Manager to External Secrets to a Kubernetes Secret.
* **The GPU node group is scaled to zero.** vLLM costs nothing until you scale it up. With no GPU node the gateway's `qwen-vllm` model fails fast
  and traffic fails over to Nova: the default state of the deployment is itself a failover demo.
* **Demo environment trade-offs** single NAT, single-AZ RDS, no Redis TLS, CI role is cluster-admin, public EKS endpoint (IAM-authenticated).
  Production changes: Multi-AZ RDS, Redis TLS + AUTH, namespace-scoped CI access, private endpoint + VPN/bastion, per-AZ NAT, WAF on the ALB.
* **Teardown** removes data. Back up any required data and review [the teardown script](../deploy/teardown.sh) before destroying stacks. Verify that the load balancer and other billable resources have been removed afterward.

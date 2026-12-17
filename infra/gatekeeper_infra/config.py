from __future__ import annotations

import os
from dataclasses import dataclass

import aws_cdk as cdk


@dataclass(frozen=True)
class Config:
    account: str
    region: str
    cluster_name: str
    admin_principal_arn: str            # who gets cluster-admin via an EKS access entry
    github_repo: str | None             # "owner/repo": enables the keyless CI deploy role
    github_oidc_provider_arn: str | None  # reuse an existing GitHub OIDC provider (one per account allowed)
    gpu_capacity: str                   # SPOT | ON_DEMAND
    general_nodes: int
    db_instance: str                    # e.g. t4g.small
    budget_usd: float | None
    alert_email: str | None

    @property
    def env(self) -> cdk.Environment:
        return cdk.Environment(account=self.account, region=self.region)


def load_config(app: cdk.App) -> Config:
    def ctx(key: str, default=None):
        value = app.node.try_get_context(key)
        return default if value in (None, "") else value

    account = os.environ.get("CDK_DEFAULT_ACCOUNT") or ctx("account")
    if not account:
        raise ValueError("AWS account unknown: run with credentials configured (CDK_DEFAULT_ACCOUNT) or pass -c account=123456789012")
    admin = ctx("admin_principal_arn")
    if not admin:
        raise ValueError(
            "Pass your IAM principal so you can use kubectl: cdk deploy -c admin_principal_arn=arn:aws:iam::<account>:role/<role-or-user> "
            "(see `aws sts get-caller-identity`; for SSO use the role ARN without the /aws-reserved/... path)"
        )
    gpu = str(ctx("gpu_capacity", "SPOT")).upper()
    if gpu not in {"SPOT", "ON_DEMAND"}:
        raise ValueError("gpu_capacity must be SPOT or ON_DEMAND")
    budget = ctx("budget_usd")
    return Config(
        account=str(account),
        region=str(ctx("region", os.environ.get("CDK_DEFAULT_REGION") or "us-east-1")),
        cluster_name=str(ctx("cluster_name", "gatekeeper")),
        admin_principal_arn=str(admin),
        github_repo=ctx("github_repo"),
        github_oidc_provider_arn=ctx("github_oidc_provider_arn"),
        gpu_capacity=gpu,
        general_nodes=int(ctx("general_nodes", 2)),
        db_instance=str(ctx("db_instance", "t4g.small")),
        budget_usd=float(budget) if budget is not None else None,
        alert_email=ctx("alert_email"),
    )

#!/usr/bin/env python3
"""Gatekeeper on AWS: VPC -> EKS (+add-ons, IRSA, ECR, CI deploy role) -> RDS/Redis/Secrets.

    cd infra
    pip install -r requirements.txt
    cdk synth -c admin_principal_arn=<your IAM principal ARN>

Required context: admin_principal_arn.  See README.md for every option.
"""
import aws_cdk as cdk
from gatekeeper_infra.budget import BudgetStack
from gatekeeper_infra.cluster import ClusterStack
from gatekeeper_infra.config import load_config
from gatekeeper_infra.data import DataStack
from gatekeeper_infra.network import NetworkStack

app = cdk.App()
cfg = load_config(app)

network = NetworkStack(app, "gatekeeper-network", cfg=cfg)
cluster = ClusterStack(app, "gatekeeper-cluster", cfg=cfg, vpc=network.vpc)
# The data stack opens RDS/Redis to the cluster's security group, so it depends on the cluster stack
# (not the other way round): the cluster never needs database endpoints, pods read them from Secrets Manager.
data = DataStack(app, "gatekeeper-data", cfg=cfg, vpc=network.vpc, cluster_security_group_id=cluster.cluster.cluster_security_group_id)
data.add_dependency(cluster)

if cfg.alert_email:
    BudgetStack(app, "gatekeeper-budget", cfg=cfg)

for stack in app.node.children:
    if isinstance(stack, cdk.Stack):
        cdk.Tags.of(stack).add("project", "gatekeeper")

app.synth()

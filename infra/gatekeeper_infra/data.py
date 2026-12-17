from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_elasticache as elasticache
from aws_cdk import aws_rds as rds
from aws_cdk import aws_secretsmanager as secretsmanager
from constructs import Construct

from .config import Config

ISOLATED = ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED)


def _generated(scope: Construct, construct_id: str, name: str, length: int = 48) -> secretsmanager.Secret:
    """A random URL/shell-safe secret (letters and digits only) kept in Secrets Manager."""
    return secretsmanager.Secret(
        scope, construct_id, secret_name=name, removal_policy=cdk.RemovalPolicy.DESTROY,
        generate_secret_string=secretsmanager.SecretStringGenerator(password_length=length, exclude_punctuation=True),
    )


class DataStack(cdk.Stack):
    """RDS Postgres (pgvector), ElastiCache Redis, and every secret the pods read through External Secrets."""

    def __init__(self, scope: Construct, construct_id: str, *, cfg: Config, vpc: ec2.IVpc, cluster_security_group_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, env=cfg.env, **kwargs)
        pods = ec2.Peer.security_group_id(cluster_security_group_id)

        # ------------------------------------------------------------------ Postgres
        db_sg = ec2.SecurityGroup(self, "DbSg", vpc=vpc, description="Gatekeeper Postgres", allow_all_outbound=False)
        db_sg.add_ingress_rule(pods, ec2.Port.tcp(5432), "EKS pods and nodes")

        self.db = db = rds.DatabaseInstance(
            self, "Postgres",
            instance_identifier="gatekeeper",
            # Major version only: RDS picks its current minor, so the stack does not rot when a minor is retired.
            engine=rds.DatabaseInstanceEngine.postgres(version=rds.PostgresEngineVersion.of("16", "16")),
            instance_type=ec2.InstanceType(cfg.db_instance),
            vpc=vpc, vpc_subnets=ISOLATED, security_groups=[db_sg], publicly_accessible=False,
            database_name="gatekeeper",
            credentials=rds.Credentials.from_generated_secret("gatekeeper_admin", secret_name="gatekeeper/rds-master"),
            allocated_storage=20, max_allocated_storage=50, storage_type=rds.StorageType.GP3, storage_encrypted=True,
            multi_az=False,   # demo: single AZ. Production: True.
            backup_retention=cdk.Duration.days(1),
            deletion_protection=False, delete_automated_backups=True, removal_policy=cdk.RemovalPolicy.DESTROY,
            auto_minor_version_upgrade=True,
        )

        # ------------------------------------------------------------------ Redis (rate limits + budgets)
        redis_sg = ec2.SecurityGroup(self, "RedisSg", vpc=vpc, description="Gatekeeper Redis", allow_all_outbound=False)
        redis_sg.add_ingress_rule(pods, ec2.Port.tcp(6379), "EKS pods and nodes")
        subnet_group = elasticache.CfnSubnetGroup(
            self, "RedisSubnets", description="gatekeeper redis",
            subnet_ids=vpc.select_subnets(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED).subnet_ids,
        )
        redis = elasticache.CfnReplicationGroup(
            self, "Redis",
            replication_group_description="gatekeeper rate limits and budgets",
            engine="redis", engine_version="7.1", cache_node_type="cache.t4g.micro",
            num_cache_clusters=1, automatic_failover_enabled=False,
            cache_subnet_group_name=subnet_group.ref, security_group_ids=[redis_sg.security_group_id],
            at_rest_encryption_enabled=True,
            transit_encryption_enabled=False,   # in-VPC and isolated; enable TLS (and rediss://) for production
        )
        redis.add_dependency(subnet_group)

        # ------------------------------------------------------------------ secrets (names are what the ExternalSecret manifests reference)
        _generated(self, "AdminToken", "gatekeeper/admin-token")
        _generated(self, "AppDbPassword", "gatekeeper/app-db-password", 40)
        _generated(self, "VllmApiKey", "gatekeeper/vllm-api-key")
        _generated(self, "DashboardPassword", "gatekeeper/dashboard-password", 24)
        secretsmanager.Secret(
            self, "InfraEndpoints", secret_name="gatekeeper/infra", removal_policy=cdk.RemovalPolicy.DESTROY,
            description="Non-secret endpoints, read by the same External Secrets mechanism as the credentials",
            secret_object_value={
                "db_host": cdk.SecretValue.unsafe_plain_text(db.db_instance_endpoint_address),
                "redis_host": cdk.SecretValue.unsafe_plain_text(redis.attr_primary_end_point_address),
            },
        )

        cdk.CfnOutput(self, "DbEndpoint", value=db.db_instance_endpoint_address)
        cdk.CfnOutput(self, "RedisEndpoint", value=redis.attr_primary_end_point_address)
        cdk.CfnOutput(self, "AdminTokenSecret", value="gatekeeper/admin-token", description="aws secretsmanager get-secret-value --secret-id ...")
        cdk.CfnOutput(self, "DashboardPasswordSecret", value="gatekeeper/dashboard-password")

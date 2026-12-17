from __future__ import annotations

import json
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_eks as eks
from aws_cdk import aws_iam as iam
from aws_cdk.lambda_layer_kubectl_v33 import KubectlV33Layer
from constructs import Construct

from .config import Config

# Keep in sync with requirements.txt (kubectl layer) - the layer's kubectl must be within one minor version of the cluster.
K8S_VERSION = "1.33"

# Pinned on purpose: these were the current releases when this stack was written. Bump deliberately.
ESO_CHART_VERSION = "2.15.0"            # external-secrets (serves the external-secrets.io/v1 API)
LBC_CHART_VERSION = "3.6.3"             # aws-load-balancer-controller; IAM policy below is the matching v3.6.3 file
NVIDIA_PLUGIN_CHART_VERSION = "0.20.1"  # nvidia-device-plugin

APP_NAMESPACE = "gatekeeper"
POLICY_FILE = Path(__file__).resolve().parents[1] / "policies" / "aws-load-balancer-controller-v3.6.3.json"


class ClusterStack(cdk.Stack):
    """EKS cluster, node groups, add-ons, IRSA roles, image repositories and the CI deploy role."""

    def __init__(self, scope: Construct, construct_id: str, *, cfg: Config, vpc: ec2.IVpc, **kwargs) -> None:
        super().__init__(scope, construct_id, env=cfg.env, **kwargs)

        # ------------------------------------------------------------------ cluster
        self.cluster = cluster = eks.Cluster(
            self, "Cluster",
            cluster_name=cfg.cluster_name,
            version=eks.KubernetesVersion.of(K8S_VERSION),
            kubectl_layer=KubectlV33Layer(self, "KubectlLayer"),
            vpc=vpc,
            vpc_subnets=[ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS)],
            default_capacity=0,
            endpoint_access=eks.EndpointAccess.PUBLIC_AND_PRIVATE,   # IAM-authenticated; see README for hardening options
            authentication_mode=eks.AuthenticationMode.API_AND_CONFIG_MAP,
            cluster_logging=[eks.ClusterLoggingTypes.API, eks.ClusterLoggingTypes.AUDIT],
        )

        # The identity that runs `cdk deploy` is a CloudFormation role, not you: grant yourself admin explicitly.
        cluster.grant_access(
            "AdminAccess", cfg.admin_principal_arn,
            [eks.AccessPolicy.from_access_policy_name("AmazonEKSClusterAdminPolicy", access_scope_type=eks.AccessScopeType.CLUSTER)],
        )

        general = cluster.add_nodegroup_capacity(
            "General",
            nodegroup_name="general",
            instance_types=[ec2.InstanceType("t3.medium")],
            min_size=1, desired_size=cfg.general_nodes, max_size=4,
            ami_type=eks.NodegroupAmiType.AL2023_X86_64_STANDARD,
            disk_size=30,
        )

        # GPU group for vLLM. Scaled to ZERO by default so it costs nothing until you bring it up (README / guide ch. 08).
        gpu = cluster.add_nodegroup_capacity(
            "Gpu",
            nodegroup_name="gpu",
            instance_types=[ec2.InstanceType("g5.xlarge")],
            capacity_type=eks.CapacityType.SPOT if cfg.gpu_capacity == "SPOT" else eks.CapacityType.ON_DEMAND,
            ami_type=eks.NodegroupAmiType.AL2023_X86_64_NVIDIA,
            min_size=0, desired_size=0, max_size=1,
            disk_size=100,   # container image (~10 GB) + model weights (~15 GB for Qwen2.5-7B)
            labels={"workload": "gpu"},
            taints=[eks.TaintSpec(key="nvidia.com/gpu", value="true", effect=eks.TaintEffect.NO_SCHEDULE)],
        )

        metrics_server = eks.CfnAddon(
            self, "MetricsServer", addon_name="metrics-server", cluster_name=cluster.cluster_name, resolve_conflicts="OVERWRITE",
        )
        metrics_server.node.add_dependency(general)   # needs nodes to run on (HPA reads from it)

        # ------------------------------------------------------------------ namespaces (created before the IRSA service accounts)
        ns_app = cluster.add_manifest("NamespaceGatekeeper", {
            "apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": APP_NAMESPACE, "labels": {
                "pod-security.kubernetes.io/enforce": "baseline", "pod-security.kubernetes.io/warn": "restricted"}},
        })
        ns_eso = cluster.add_manifest("NamespaceExternalSecrets", {
            "apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "external-secrets"},
        })

        # ------------------------------------------------------------------ gateway IRSA: Bedrock only
        gateway_sa = cluster.add_service_account("GatewayServiceAccount", name="gatekeeper-gateway", namespace=APP_NAMESPACE)
        gateway_sa.node.add_dependency(ns_app)
        gateway_sa.add_to_principal_policy(iam.PolicyStatement(
            sid="InvokeNovaAndTitan",
            actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources=[
                "arn:aws:bedrock:*::foundation-model/amazon.nova-*",
                "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-*",
                f"arn:aws:bedrock:*:{self.account}:inference-profile/*",
            ],
        ))

        # ------------------------------------------------------------------ External Secrets Operator (reads Secrets Manager)
        eso_sa = cluster.add_service_account("EsoServiceAccount", name="external-secrets", namespace="external-secrets")
        eso_sa.node.add_dependency(ns_eso)
        eso_sa.add_to_principal_policy(iam.PolicyStatement(
            sid="ReadGatekeeperSecrets",
            actions=["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"],
            # A name pattern (not a reference to the data stack) so this stack never depends on the data stack.
            resources=[f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:gatekeeper/*"],
        ))
        eso = cluster.add_helm_chart(
            "ExternalSecrets", chart="external-secrets", repository="https://charts.external-secrets.io",
            release="external-secrets", namespace="external-secrets", version=ESO_CHART_VERSION,
            create_namespace=False, wait=True, timeout=cdk.Duration.minutes(10),
            values={"serviceAccount": {"create": False, "name": "external-secrets"}},
        )
        eso.node.add_dependency(eso_sa)
        eso.node.add_dependency(general)

        # ------------------------------------------------------------------ AWS Load Balancer Controller (Ingress -> ALB)
        lbc_sa = cluster.add_service_account("LbcServiceAccount", name="aws-load-balancer-controller", namespace="kube-system")
        controller_policy = json.loads(POLICY_FILE.read_text(encoding="utf-8"))
        for statement in controller_policy["Statement"]:
            lbc_sa.add_to_principal_policy(iam.PolicyStatement.from_json(statement))
        lbc = cluster.add_helm_chart(
            "AwsLoadBalancerController", chart="aws-load-balancer-controller", repository="https://aws.github.io/eks-charts",
            release="aws-load-balancer-controller", namespace="kube-system", version=LBC_CHART_VERSION,
            wait=True, timeout=cdk.Duration.minutes(10),
            values={
                "clusterName": cluster.cluster_name, "region": self.region, "vpcId": vpc.vpc_id,
                "serviceAccount": {"create": False, "name": "aws-load-balancer-controller"},
            },
        )
        lbc.node.add_dependency(lbc_sa)
        lbc.node.add_dependency(general)

        # ------------------------------------------------------------------ NVIDIA device plugin (exposes nvidia.com/gpu to pods)
        nvidia = cluster.add_helm_chart(
            "NvidiaDevicePlugin", chart="nvidia-device-plugin", repository="https://nvidia.github.io/k8s-device-plugin",
            release="nvidia-device-plugin", namespace="nvidia-device-plugin", version=NVIDIA_PLUGIN_CHART_VERSION,
            create_namespace=True, wait=False,   # GPU nodes may be scaled to 0, so there is nothing to wait for
            values={
                "nodeSelector": {"workload": "gpu"},
                "tolerations": [{"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}],
                "affinity": None,   # null removes the chart's default (needs Node Feature Discovery labels we do not run)
            },
        )
        nvidia.node.add_dependency(gpu)

        # ------------------------------------------------------------------ image repositories
        self.repositories: dict[str, ecr.Repository] = {}
        for name in ("gateway", "dashboard", "mock-llm"):
            self.repositories[name] = ecr.Repository(
                self, f"Repo{name.title().replace('-', '')}",
                repository_name=f"gatekeeper/{name}",
                image_scan_on_push=True,
                image_tag_mutability=ecr.TagMutability.MUTABLE,
                removal_policy=cdk.RemovalPolicy.DESTROY, empty_on_delete=True,
                lifecycle_rules=[ecr.LifecycleRule(max_image_count=10, description="keep the last 10 images")],
            )

        # ------------------------------------------------------------------ keyless CI deploy role (GitHub OIDC)
        self.deploy_role: iam.Role | None = None
        if cfg.github_repo:
            provider = (
                iam.OpenIdConnectProvider.from_open_id_connect_provider_arn(self, "GithubOidc", cfg.github_oidc_provider_arn)
                if cfg.github_oidc_provider_arn
                else iam.OpenIdConnectProvider(self, "GithubOidc", url="https://token.actions.githubusercontent.com", client_ids=["sts.amazonaws.com"])
            )
            self.deploy_role = role = iam.Role(
                self, "GithubDeployRole", role_name="gatekeeper-github-deploy",
                assumed_by=iam.WebIdentityPrincipal(
                    provider.open_id_connect_provider_arn,
                    conditions={
                        "StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com"},
                        # only workflows running on main of this one repository can assume the role
                        "StringLike": {"token.actions.githubusercontent.com:sub": f"repo:{cfg.github_repo}:ref:refs/heads/main"},
                    },
                ),
                max_session_duration=cdk.Duration.hours(1),
            )
            for repo in self.repositories.values():
                repo.grant_pull_push(role)
            role.add_to_policy(iam.PolicyStatement(actions=["ecr:GetAuthorizationToken"], resources=["*"]))
            role.add_to_policy(iam.PolicyStatement(actions=["eks:DescribeCluster"], resources=[cluster.cluster_arn]))
            # Cluster-admin for CI is broad; narrowing it to the `gatekeeper` namespace is listed as hardening in the README.
            cluster.grant_access(
                "GithubDeployAccess", role.role_arn,
                [eks.AccessPolicy.from_access_policy_name("AmazonEKSClusterAdminPolicy", access_scope_type=eks.AccessScopeType.CLUSTER)],
            )
            cdk.CfnOutput(self, "DeployRoleArn", value=role.role_arn, description="GitHub repo variable AWS_DEPLOY_ROLE_ARN")

        # ------------------------------------------------------------------ outputs
        cdk.CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        cdk.CfnOutput(self, "Region", value=self.region)
        cdk.CfnOutput(self, "GpuNodegroupName", value=gpu.nodegroup_name, description="scale 0<->1 to start/stop vLLM")
        cdk.CfnOutput(self, "KubeconfigCommand", value=f"aws eks update-kubeconfig --name {cluster.cluster_name} --region {self.region}")
        for name, repo in self.repositories.items():
            cdk.CfnOutput(self, f"Repo{name.title().replace('-', '')}Uri", value=repo.repository_uri)

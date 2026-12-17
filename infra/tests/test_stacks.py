"""Synth-only tests: they never touch AWS. They encode the security/cost decisions so a refactor cannot silently undo them."""
import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template
from gatekeeper_infra.cluster import ClusterStack
from gatekeeper_infra.config import load_config
from gatekeeper_infra.data import DataStack
from gatekeeper_infra.network import NetworkStack

CONTEXT = {
    "account": "111111111111",
    "region": "us-east-1",
    "admin_principal_arn": "arn:aws:iam::111111111111:role/admin",
    "github_repo": "someone/gatekeeper",
}


@pytest.fixture(scope="module")
def templates():
    app = cdk.App(context=CONTEXT)
    cfg = load_config(app)
    network = NetworkStack(app, "net", cfg=cfg)
    cluster = ClusterStack(app, "cluster", cfg=cfg, vpc=network.vpc)
    data = DataStack(app, "data", cfg=cfg, vpc=network.vpc, cluster_security_group_id=cluster.cluster.cluster_security_group_id)
    return {"net": Template.from_stack(network), "cluster": Template.from_stack(cluster), "data": Template.from_stack(data)}


def test_single_nat_gateway(templates):
    templates["net"].resource_count_is("AWS::EC2::NatGateway", 1)


def test_database_is_private_encrypted_and_not_protected_for_teardown(templates):
    templates["data"].has_resource_properties("AWS::RDS::DBInstance", {
        "PubliclyAccessible": False, "StorageEncrypted": True, "DeletionProtection": False,
    })


def test_redis_encrypted_at_rest(templates):
    templates["data"].has_resource_properties("AWS::ElastiCache::ReplicationGroup", {"AtRestEncryptionEnabled": True})


def test_no_security_group_is_open_to_the_internet(templates):
    for name in ("data", "cluster"):
        for sg in templates[name].find_resources("AWS::EC2::SecurityGroup").values():
            for rule in sg["Properties"].get("SecurityGroupIngress", []) or []:
                assert rule.get("CidrIp") != "0.0.0.0/0", f"{name}: world-open ingress rule {rule}"


def test_gpu_nodegroup_is_scaled_to_zero_and_tainted(templates):
    groups = templates["cluster"].find_resources("AWS::EKS::Nodegroup")
    gpu = [g["Properties"] for g in groups.values() if g["Properties"].get("NodegroupName") == "gpu"]
    assert len(gpu) == 1
    assert gpu[0]["ScalingConfig"]["MinSize"] == 0 and gpu[0]["ScalingConfig"]["DesiredSize"] == 0
    assert gpu[0]["Taints"][0]["Key"] == "nvidia.com/gpu"
    assert gpu[0]["CapacityType"] == "SPOT"


def test_ecr_repositories_scan_on_push(templates):
    repos = templates["cluster"].find_resources("AWS::ECR::Repository")
    assert len(repos) == 3
    for repo in repos.values():
        assert repo["Properties"]["ImageScanningConfiguration"]["ScanOnPush"] is True


def test_ci_role_trusts_only_main_of_this_repo(templates):
    roles = templates["cluster"].find_resources("AWS::IAM::Role", {"Properties": {"RoleName": "gatekeeper-github-deploy"}})
    assert len(roles) == 1
    trust = json.dumps(next(iter(roles.values()))["Properties"]["AssumeRolePolicyDocument"])
    assert "repo:someone/gatekeeper:ref:refs/heads/main" in trust
    assert "sts.amazonaws.com" in trust


def test_gateway_role_can_only_invoke_bedrock_models(templates):
    policies = templates["cluster"].find_resources("AWS::IAM::Policy")
    statements = [s for p in policies.values() for s in p["Properties"]["PolicyDocument"]["Statement"] if s.get("Sid") == "InvokeNovaAndTitan"]
    assert statements, "gateway IRSA policy not found"
    assert set(statements[0]["Action"]) == {"bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"}


def test_secrets_exist_under_the_expected_names(templates):
    names = {s["Properties"].get("Name") for s in templates["data"].find_resources("AWS::SecretsManager::Secret").values()}
    assert {"gatekeeper/admin-token", "gatekeeper/app-db-password", "gatekeeper/vllm-api-key",
            "gatekeeper/dashboard-password", "gatekeeper/infra"} <= names


def test_admin_principal_is_required():
    app = cdk.App(context={"account": "111111111111"})
    with pytest.raises(ValueError, match="admin_principal_arn"):
        load_config(app)

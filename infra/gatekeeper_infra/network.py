from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from constructs import Construct

from .config import Config


class NetworkStack(cdk.Stack):
    """Two AZs, one NAT gateway (cost), three subnet tiers.

    public    ALBs only
    private   EKS nodes and pods (the VPC CNI gives every pod a VPC IP, hence the large /22)
    isolated  RDS and Redis: no route to the internet at all
    """

    def __init__(self, scope: Construct, construct_id: str, *, cfg: Config, **kwargs) -> None:
        super().__init__(scope, construct_id, env=cfg.env, **kwargs)

        self.vpc = ec2.Vpc(
            self, "Vpc",
            vpc_name="gatekeeper",
            ip_addresses=ec2.IpAddresses.cidr("10.20.0.0/16"),
            max_azs=2,
            nat_gateways=1,   # single NAT: ~$32/month cheaper than one per AZ; an AZ outage loses egress (fine for a demo)
            subnet_configuration=[
                ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24),
                ec2.SubnetConfiguration(name="private", subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS, cidr_mask=22),
                ec2.SubnetConfiguration(name="isolated", subnet_type=ec2.SubnetType.PRIVATE_ISOLATED, cidr_mask=24),
            ],
        )
        # ECR image layers come from S3: a free gateway endpoint keeps those pulls off the NAT.
        self.vpc.add_gateway_endpoint("S3", service=ec2.GatewayVpcEndpointAwsService.S3)

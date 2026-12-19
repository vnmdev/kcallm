"""One-time infrastructure for app-only releases from GitHub Actions."""

from aws_cdk import CfnOutput, Stack
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm


def add_releases(stack: Stack, instance: str, server_role: iam.Role) -> None:
    images = ecr.Repository(
        stack,
        "Releases",
        image_tag_mutability=ecr.TagMutability.IMMUTABLE,
        lifecycle_rules=[ecr.LifecycleRule(max_image_count=10)],
    )
    images.grant_pull(server_role)
    provider = iam.CfnOIDCProvider(
        stack,
        "GitHub",
        url="https://token.actions.githubusercontent.com",
        client_id_list=["sts.amazonaws.com"],
    )
    # GitHub's immutable subject includes both the organization and repository IDs.
    subject = "repo:vnmdev@36103496/kcallm@1464650852:ref:refs/heads/main"
    role = iam.Role(
        stack,
        "ReleaseRole",
        assumed_by=iam.FederatedPrincipal(
            provider.attr_arn,
            {
                "StringEquals": {
                    "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                    "token.actions.githubusercontent.com:sub": subject,
                }
            },
            "sts:AssumeRoleWithWebIdentity",
        ),
    )
    images.grant_pull_push(role)
    document = ssm.CfnDocument(
        stack,
        "ReleaseApp",
        document_type="Command",
        update_method="NewVersion",
        content={
            "schemaVersion": "2.2",
            "description": "Deploy a KcaLLM release after a successful private backup",
            "parameters": {
                "tag": {"type": "String", "allowedPattern": "^[a-f0-9]{40}-[0-9]+-[0-9]+$"}
            },
            "mainSteps": [
                {
                    "action": "aws:runShellScript",
                    "name": "release",
                    "inputs": {
                        "timeoutSeconds": "600",
                        "runCommand": [
                            "set -eu",
                            "exec 9>/run/kcallm-release.lock",
                            "flock -n 9",
                            "/opt/kcallm/backup.sh",
                            f"image='{images.repository_uri}:" + "{{ tag }}'",
                            f'/opt/kcallm/update.sh {stack.region} "$image"',
                            "for app in app app-private; do",
                            "  for i in $(seq 40); do",
                            """    state=$(docker inspect "$app" | python3 -c '"""
                            "import json,sys; c=json.load(sys.stdin)[0]; "
                            'print(c["Config"]["Image"],c["State"]["Health"]["Status"])'
                            """')""",
                            '    [ "$state" = "$image healthy" ] && break',
                            "    sleep 3",
                            "  done",
                            '  test "$state" = "$image healthy"',
                            "done",
                        ],
                    },
                }
            ],
        },
    )
    role.add_to_policy(
        iam.PolicyStatement(
            actions=["ssm:SendCommand"],
            resources=[
                stack.format_arn(service="ssm", resource="document", resource_name=document.ref),
                stack.format_arn(service="ec2", resource="instance", resource_name=instance),
            ],
        )
    )
    role.add_to_policy(iam.PolicyStatement(actions=["ssm:GetCommandInvocation"], resources=["*"]))
    CfnOutput(stack, "ReleaseRoleArn", value=role.role_arn)
    CfnOutput(stack, "ReleaseRepository", value=images.repository_uri)
    CfnOutput(stack, "ReleaseDocument", value=document.ref)

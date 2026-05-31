import os
from aws_cdk import (
    Stack, Duration, RemovalPolicy,
    aws_lambda as lambda_,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_events as events,
    aws_events_targets as targets,
)
from constructs import Construct


class AiNewsDigestStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs):
        super().__init__(scope, construct_id, **kwargs)

        # DynamoDB — 去重记录，TTL 7 天自动清理
        sent_table = dynamodb.Table(
            self, "SentTable",
            table_name="ai-news-sent",
            partition_key=dynamodb.Attribute(name="url", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="expires_at",
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Lambda — 打包 lambda/ 目录（含 feedparser 依赖）
        fn = lambda_.Function(
            self, "DigestFn",
            function_name="ai-news-digest",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="lambda_function.lambda_handler",
            code=lambda_.Code.from_asset(
                "lambda",
                bundling={
                    "image": lambda_.Runtime.PYTHON_3_12.bundling_image,
                    "command": [
                        "bash", "-c",
                        "pip install -r requirements.txt -t /asset-output && cp -r . /asset-output",
                    ],
                },
            ),
            timeout=Duration.seconds(180),
            memory_size=256,
            environment={
                "DIGEST_EMAIL": os.environ.get("DIGEST_EMAIL", ""),
            },
        )

        # Lambda 权限：SES + Bedrock + DynamoDB
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ses:SendRawEmail", "ses:SendEmail"],
            resources=["*"],
        ))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel", "bedrock:Converse"],
            resources=[f"arn:aws:bedrock:{self.region}::foundation-model/moonshotai.kimi-k2.5"],
        ))
        sent_table.grant_read_write_data(fn)

        # EventBridge — 日报：每天 09:00 北京时间（UTC 01:00）
        events.Rule(
            self, "DailyRule",
            rule_name="ai-news-digest-daily",
            description="每天北京时间 09:00 触发 AI 日报",
            schedule=events.Schedule.cron(hour="1", minute="0"),
            targets=[targets.LambdaFunction(fn)],
        )

        # EventBridge — 周报：每周五 18:00 北京时间（UTC 10:00）
        events.Rule(
            self, "WeeklyRule",
            rule_name="ai-news-digest-weekly",
            description="每周五北京时间 18:00 触发 AI 周报",
            schedule=events.Schedule.cron(hour="10", minute="0", week_day="FRI"),
            targets=[targets.LambdaFunction(
                fn,
                event=events.RuleTargetInput.from_object({"mode": "weekly"}),
            )],
        )

# AI 日报 · 每日 AI 资讯推送

每天自动抓取全球主流 AI 媒体，由 Kimi K2.5 筛选翻译，发送到邮箱。

## 功能

- **日报**：每天 09:00（北京时间）推送 10 条精选 AI 资讯
- **周报**：每周五 18:00（北京时间）推送本周最重要的 5 条
- 15 个 RSS 源：官方博客（OpenAI、Anthropic、Google AI、DeepMind、Microsoft AI、NVIDIA、Hugging Face）+ 国际媒体（MIT Tech Review、VentureBeat、TechCrunch、The Verge、Ars Technica、Wired）+ 国内媒体（量子位、雷峰网）
- DynamoDB 去重，7 天内不重复推送同一篇文章
- 选题标准针对 AWS 解决方案架构师定制

## 架构

```
EventBridge (日报/周报定时)
    └─> Lambda: ai-news-digest
            ├─ feedparser 抓取 15 个 RSS 源
            ├─ DynamoDB 过滤已发送文章
            ├─ Bedrock Kimi K2.5 选稿 + 翻译 + 摘要
            └─ SES 发送 HTML 邮件
```

## 目录结构

```
ai-news-digest/
├── app.py                  # CDK 入口
├── cdk.json                # CDK 配置
├── requirements.txt        # CDK 依赖
├── infra/
│   └── stack.py            # 基础设施定义（Lambda、DynamoDB、EventBridge、IAM）
└── lambda/
    ├── lambda_function.py  # 业务代码
    └── requirements.txt    # feedparser
```

## 部署

```bash
# 首次
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cdk bootstrap
cdk deploy

# 后续更新
cdk deploy --require-approval never
```

## 手动触发

```bash
# 触发日报
aws lambda invoke --function-name ai-news-digest \
  --cli-binary-format raw-in-base64-out \
  --payload '{"mode":"daily"}' /tmp/out.json

# 触发周报
aws lambda invoke --function-name ai-news-digest \
  --cli-binary-format raw-in-base64-out \
  --payload '{"mode":"weekly"}' /tmp/out.json
```

## License

MIT - see the [LICENSE](LICENSE) file for details.

## 免责声明

- 本项目仅供个人学习和信息汇总使用，不用于任何商业目的。
- 所有新闻内容版权归原始发布媒体所有，本项目仅通过公开 RSS Feed 获取摘要信息，并附有原文链接，不存储或二次分发完整文章内容。
- AI 生成的中文摘要由 Kimi K2.5 自动翻译生成，可能存在偏差或不准确之处，请以原文为准。
- 本项目对因使用本工具所产生的任何直接或间接损失不承担责任。

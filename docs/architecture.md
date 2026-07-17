# 架构文档

## 目标

验证一条全托管、无服务器的每日/每周 AI 资讯自动推送链路：由 EventBridge 定时触发 Lambda，抓取多个 RSS 源，用 Bedrock 上的 Kimi K2.5 完成选稿、翻译与摘要，最终通过 SES 把 HTML 邮件发送到指定邮箱，全程不需要常驻服务器。

## 组件

- **Amazon EventBridge**：两条定时规则
  - `ai-news-digest-daily`：`cron(0 1 * * ? *)`（UTC 01:00 = 北京时间 09:00），触发日报，payload `{"mode":"daily"}`
  - `ai-news-digest-weekly`：`cron(0 10 ? * FRI *)`（UTC 周五 10:00 = 北京时间周五 18:00），触发周报，payload `{"mode":"weekly"}`
- **AWS Lambda**（函数名 `ai-news-digest`，Python 3.12，256 MB / 180s 超时）：唯一的业务计算单元，依次完成抓取、去重、选稿翻译、拼装邮件、发送、写去重记录
- **15 个外部 RSS 源**：官方博客（OpenAI、Anthropic、Google AI、DeepMind、Microsoft AI、NVIDIA、Hugging Face）+ 国际媒体（MIT Tech Review、VentureBeat、TechCrunch、The Verge、Ars Technica、Wired）+ 国内媒体（量子位、雷峰网），Lambda 用 `feedparser` 直接 HTTP 拉取
- **Amazon DynamoDB**（表 `ai-news-sent`，PK `url`，`expires_at` 做 TTL）：记录已推送过的文章链接，7 天内不重复推送，同时用于批量查询去重
- **Amazon Bedrock**（`moonshotai.kimi-k2.5`，`us-east-1`）：通过 `bedrock-runtime` 的 `Converse` API，对候选文章做筛选、中文翻译和摘要，返回结构化 JSON
- **Amazon SES**（`us-east-1`，`send_raw_email`）：发送 HTML 格式的日报/周报邮件，发件地址与收件地址都取自同一个环境变量 `DIGEST_EMAIL`
- **AWS CDK**（`infra/stack.py` + `app.py`）：一键部署 Lambda、DynamoDB、EventBridge 规则及配套 IAM 权限

## 架构图

```mermaid
flowchart LR
  subgraph AWS["AWS 账号 · us-east-1"]
    EB1["EventBridge Rule\nai-news-digest-daily\nUTC 01:00 = 北京 09:00"]
    EB2["EventBridge Rule\nai-news-digest-weekly\nUTC 周五 10:00 = 北京周五 18:00"]

    subgraph Fn["Lambda: ai-news-digest\nPython 3.12 · 256MB/180s"]
      Fetch["fetch_news()\nfeedparser 抓取 15 个 RSS 源\n+ 跨源标题去重"]
      Filter["filter_sent()\n按 DynamoDB 过滤已发送文章"]
      LLM["translate_and_summarize()\nBedrock Converse 选稿+翻译+摘要"]
      Build["build_html()\n拼装日报/周报 HTML"]
      Send["send_raw_email()"]
      Mark["mark_sent()\n写入去重记录 TTL 7 天"]
    end

    DDB[("DynamoDB\nai-news-sent\nPK: url / TTL: expires_at")]
    Bedrock["Amazon Bedrock\nmoonshotai.kimi-k2.5"]
    SES["Amazon SES"]
  end

  RSS[("15 个外部 RSS 源\nOpenAI / Anthropic / Google AI / DeepMind /\nMicrosoft AI / NVIDIA / Hugging Face /\nMIT Tech Review / VentureBeat / TechCrunch /\nThe Verge / Ars Technica / Wired / 量子位 / 雷峰网")]
  Recipient["收件人邮箱\nDIGEST_EMAIL（发件=收件）"]

  EB1 -->|"invoke {mode: daily}"| Fetch
  EB2 -->|"invoke {mode: weekly}"| Fetch
  Fetch -->|HTTP GET| RSS
  Fetch --> Filter
  Filter <-->|batch_get_item| DDB
  Filter --> LLM
  LLM -->|Converse API| Bedrock
  LLM --> Build
  Build --> Send
  Send -->|SendRawEmail| SES
  SES -->|HTML 邮件| Recipient
  Send --> Mark
  Mark -->|batch_writer put_item| DDB
```

## 数据流说明

EventBridge 按两条独立的 cron 规则唤醒同一个 Lambda 函数：日报规则每天送入 `{"mode":"daily"}`，周报规则每周五送入 `{"mode":"weekly"}`，决定抓取深度和精选条数。

Lambda 先用 `feedparser` 并发拉取 15 个 RSS 源并跨源去重，再用文章链接查 DynamoDB `ai-news-sent` 表过滤近 7 天已推送的文章。剩余候选连同定制 Prompt 一并传给 Bedrock 的 `moonshotai.kimi-k2.5` 模型，完成选题、中文标题、摘要的结构化输出。

Lambda 用返回结果拼出 HTML 邮件，通过 SES `send_raw_email` 发送给 `DIGEST_EMAIL`。发送成功后才把本次推送的 URL 写回 DynamoDB 并设 7 天 TTL；若选稿失败或候选为空，直接跳过发送，不写去重记录。

## 关键技术点

- **模型 ID 与最小权限**：Bedrock 调用固定使用 `moonshotai.kimi-k2.5`，IAM 策略里 `bedrock:InvokeModel`/`bedrock:Converse` 的 `resources` 直接限定到 `arn:aws:bedrock:{region}::foundation-model/moonshotai.kimi-k2.5` 这一个 foundation model，不做通配。
- **Prompt 分层设计**：`DAILY_PROMPT` 和 `WEEKLY_PROMPT` 是两套独立模板。日报按"云厂商 AI 服务 > 大模型发布 > 基础设施成本 > 企业落地 > 行业事件 > 头部公司动态"六级优先级筛 10 条，摘要 120-150 字；周报只挑本周最有行业影响力的 5 条，摘要拉长到 200-250 字并要求有背景-事件-影响-启示的纵深结构，选题标准都明确面向 AWS 解决方案架构师读者。
- **去重两阶段**：抓取阶段做跨源标题去重（避免同一新闻被多家媒体重复计入候选），发送前再用 DynamoDB `ai-news-sent` 做 7 天窗口的历史去重；`batch_get_item`/`batch_writer` 都按 100 条一批处理以符合 DynamoDB 批量接口上限。
- **发件人=收件人**：`SENDER`、`RECIPIENT` 都读同一个 `DIGEST_EMAIL` 环境变量，是个人订阅场景的简化设计；在 SES 未退出沙箱前，这一个地址需要同时完成发件与收件身份验证。
- **失败即跳过**：`translate_and_summarize()` 若 Bedrock 调用异常或返回内容里解析不出 JSON 数组，会直接返回空列表，Lambda 据此提前返回 500 并跳过发送，避免发出空邮件或产生脏的去重记录（`mark_sent()` 只在 `send_raw_email` 成功后才执行）。
- **CDK 打包方式**：`infra/stack.py` 用 `lambda_.Code.from_asset("lambda", bundling=...)`，在 `python3.12` 官方构建镜像里执行 `pip install -r requirements.txt -t /asset-output && cp -r . /asset-output`，把 `feedparser` 依赖和业务代码一起打进部署包，无需额外的 Lambda Layer。

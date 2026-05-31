#!/usr/bin/env python3
"""AI news digest — daily (10 items) and weekly (5 items) modes."""

import json
import os
import re
import html
import boto3
import feedparser
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

SENDER        = os.environ["DIGEST_EMAIL"]
RECIPIENT     = os.environ["DIGEST_EMAIL"]
SES_REGION    = "us-east-1"
BEDROCK_REGION = "us-east-1"
DYNAMO_REGION = "us-east-1"
MODEL_ID      = "moonshotai.kimi-k2.5"
SENT_TABLE    = "ai-news-sent"
DEDUP_TTL_DAYS = 7

RSS_FEEDS = [
    # 官方博客（一手信息）
    ("OpenAI",          "https://openai.com/news/rss.xml"),
    ("Anthropic",       "https://www.anthropic.com/news/rss.xml"),
    ("Google AI",       "https://blog.google/technology/ai/rss/"),
    ("DeepMind",        "https://deepmind.google/blog/rss.xml"),
    ("Microsoft AI",    "https://blogs.microsoft.com/ai/feed/"),
    ("NVIDIA",          "https://blogs.nvidia.com/feed/"),
    ("Hugging Face",    "https://huggingface.co/blog/feed.xml"),
    # 国际媒体
    ("MIT Tech Review", "https://www.technologyreview.com/feed/"),
    ("VentureBeat",     "https://venturebeat.com/category/ai/feed/"),
    ("TechCrunch",      "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("The Verge",       "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("Ars Technica",    "https://feeds.arstechnica.com/arstechnica/technology-lab"),
    ("Wired",           "https://www.wired.com/feed/tag/ai/latest/rss"),
    # 国内媒体
    ("量子位",          "https://www.qbitai.com/feed"),
    ("雷峰网",          "https://www.leiphone.com/feed"),
]

FOOTER_SOURCES = "OpenAI · Anthropic · Google AI · DeepMind · Microsoft AI · NVIDIA · Hugging Face<br>MIT Tech Review · VentureBeat · TechCrunch · The Verge · Ars Technica · Wired · 量子位 · 雷峰网"

# ── 去重 ──────────────────────────────────────────────────────────────────────

def filter_sent(items):
    if not items:
        return items
    db = boto3.resource("dynamodb", region_name=DYNAMO_REGION)
    urls = [it["link"] for it in items if it.get("link")]
    if not urls:
        return items
    # batch_get_item 单次上限 100，分批处理
    sent_urls = set()
    for i in range(0, len(urls), 100):
        chunk = [{"url": u} for u in urls[i:i+100]]
        resp = db.batch_get_item(RequestItems={SENT_TABLE: {"Keys": chunk}})
        sent_urls |= {r["url"] for r in resp.get("Responses", {}).get(SENT_TABLE, [])}
    fresh = [it for it in items if it.get("link") not in sent_urls]
    skipped = len(items) - len(fresh)
    if skipped:
        print(f"去重：过滤掉 {skipped} 条近 {DEDUP_TTL_DAYS} 天内已发过的文章")
    return fresh

def mark_sent(items):
    if not items:
        return
    db = boto3.resource("dynamodb", region_name=DYNAMO_REGION)
    table = db.Table(SENT_TABLE)
    expires_at = int(datetime.now(timezone.utc).timestamp()) + DEDUP_TTL_DAYS * 86400
    with table.batch_writer() as batch:
        for item in items:
            if item.get("link"):
                batch.put_item(Item={
                    "url": item["link"],
                    "expires_at": expires_at,
                    "title": item.get("title_zh", "")[:200],
                })

# ── 抓取 ──────────────────────────────────────────────────────────────────────

def strip_tags(text):
    return re.sub(r"<[^>]+>", "", text or "").strip()

def fetch_news(max_per_feed=5):
    items = []
    for source, url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:max_per_feed]:
                pub = entry.get("published_parsed") or entry.get("updated_parsed")
                items.append({
                    "title":   html.unescape(strip_tags(entry.get("title", ""))),
                    "link":    entry.get("link", ""),
                    "summary": html.unescape(strip_tags(entry.get("summary", ""))[:500]),
                    "source":  source,
                    "ts":      datetime(*pub[:6], tzinfo=timezone.utc) if pub else datetime.now(timezone.utc),
                })
        except Exception as e:
            print(f"WARNING: 抓取 {source} 失败 — {e}")
            continue
    # 跨源去重：同一事件多源报道只保留一条
    seen, deduped = set(), []
    for item in sorted(items, key=lambda x: x["ts"], reverse=True):
        key = item["title"][:30].lower()
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped

# ── Kimi 选稿 + 翻译 ──────────────────────────────────────────────────────────

DAILY_PROMPT = """你是一位服务于 AWS 解决方案架构师的 AI 资讯编辑。读者需要每天掌握最重要的 AI 动态，以便为企业客户提供架构建议。

从以下 {n} 篇候选文章中，按优先级筛出最重要的 10 条：
1. 云厂商 AI 服务动态 — AWS Bedrock/SageMaker、Azure AI、Google Vertex AI 新功能/定价/架构变化
2. 主流大模型发布或重大更新 — 客户会问"能不能用"，架构师需第一时间知道
3. AI 基础设施与成本 — NVIDIA 新硬件、推理优化、token 定价，直接影响方案设计
4. 企业级 AI 落地 — RAG、Agent、多模态、安全合规的架构模式和真实案例
5. 行业重大事件 — 监管政策、重大融资、并购
6. 头部 AI 公司重要动态 — OpenAI、Anthropic、Google、Meta 战略调整

排除：纯消费级产品更新、无落地路径的学术论文、AI 娱乐内容。

对选出的 10 条，提供中文标题和 120-150 字摘要（结构：① 发生了什么 ② 对企业/架构师意味着什么 ③ 行动建议或关注点）。

只返回 JSON，不要其他内容：
[{{"index": 原文编号, "title_zh": "...", "summary_zh": "..."}}, ...]

候选文章：
{articles}"""

WEEKLY_PROMPT = """你是一位服务于 AWS 解决方案架构师的 AI 资讯主编。每周五为读者提供本周最重要的 AI 事件回顾。

从以下 {n} 篇候选文章中，挑出本周影响最深远的 5 条。标准：
- 只选真正改变行业格局的事件，不选"重要但平常"的日常动态
- 优先：重大产品发布、重要政策、技术突破、大额融资/并购
- 每条摘要 200-250 字，要有纵深：背景 → 事件 → 行业影响 → 对架构师/客户的启示

只返回 JSON，不要其他内容：
[{{"index": 原文编号, "title_zh": "...", "summary_zh": "..."}}, ...]

候选文章：
{articles}"""

def translate_and_summarize(items, mode="daily"):
    if not items:
        return []

    bedrock = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)
    articles = "\n".join(
        f"[{i+1}] 来源: {it['source']} | 标题: {it['title']}\n    摘要: {it['summary'] or '（无摘要）'}"
        for i, it in enumerate(items)
    )
    top_n   = 10 if mode == "daily" else 5
    template = DAILY_PROMPT if mode == "daily" else WEEKLY_PROMPT
    prompt  = template.format(n=len(items), articles=articles)

    try:
        response = bedrock.converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 6000, "temperature": 0.3},
        )
        raw = response["output"]["message"]["content"][0]["text"].strip()
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError("Kimi 返回内容中未找到 JSON 数组")
        selections = json.loads(match.group())
    except Exception as e:
        print(f"ERROR: Kimi 调用失败 — {e}")
        return []

    result = []
    for s in selections[:top_n]:
        idx = s.get("index", 1) - 1
        base = items[idx].copy() if 0 <= idx < len(items) else {}
        base["title_zh"]   = s.get("title_zh") or base.get("title", "")
        base["summary_zh"] = s.get("summary_zh") or base.get("summary", "")
        base.setdefault("source", "未知")
        base.setdefault("link", "")
        result.append(base)

    return result

# ── HTML 模板 ─────────────────────────────────────────────────────────────────

def build_html(items, date_str, mode="daily"):
    is_weekly = mode == "weekly"
    header_label  = "本周 AI 精选" if is_weekly else "今日 AI 要闻"
    header_sub    = f"本周最值得关注的 {len(items)} 条 AI 事件，由 Kimi K2.5 深度解读" if is_weekly else f"精选全球 {len(items)} 条重要资讯，由 Kimi K2.5 翻译摘要"
    header_color  = "#0f4c35" if is_weekly else "#1a1a2e"
    badge_color   = "#0f4c35" if is_weekly else "#1a1a2e"

    cards = ""
    for i, item in enumerate(items, 1):
        cards += f"""
    <div style="margin-bottom:28px;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.06);">
      <div style="padding:20px 24px 0;">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:12px;">
          <span style="background:{badge_color};color:#fff;font-size:12px;font-weight:700;padding:3px 10px;border-radius:20px;">#{i:02d}</span>
          <span style="font-size:12px;color:#888;">{html.escape(item.get('source',''))}</span>
        </div>
        <a href="{html.escape(item.get('link',''))}" style="text-decoration:none;color:#1a1a2e;">
          <div style="font-size:18px;font-weight:800;line-height:1.4;margin-bottom:12px;letter-spacing:-.3px;">
            {html.escape(item.get('title_zh',''))}
          </div>
        </a>
        <div style="font-size:15px;color:#444;line-height:1.8;margin-bottom:16px;">
          {html.escape(item.get('summary_zh',''))}
        </div>
      </div>
      <div style="border-top:1px solid #f0f0f0;padding:12px 24px;">
        <a href="{html.escape(item.get('link',''))}" style="font-size:13px;color:#5b6af0;font-weight:600;text-decoration:none;">
          阅读原文 →
        </a>
      </div>
    </div>"""

    title_tag = "AI 周报" if is_weekly else "AI 日报"
    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{title_tag} · {date_str}</title>
</head>
<body style="margin:0;padding:0;background:#f5f5f7;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Segoe UI',sans-serif;">
  <div style="max-width:640px;margin:0 auto;padding:32px 16px;">
    <div style="background:{header_color};border-radius:16px;padding:36px 32px;margin-bottom:28px;text-align:center;">
      <div style="font-size:12px;color:rgba(255,255,255,.5);letter-spacing:2px;text-transform:uppercase;margin-bottom:8px;">
        {date_str} · {"AI WEEKLY" if is_weekly else "AI DIGEST"}
      </div>
      <div style="font-size:32px;font-weight:900;color:#fff;margin-bottom:6px;letter-spacing:-1px;">
        {header_label}
      </div>
      <div style="font-size:14px;color:rgba(255,255,255,.6);">{header_sub}</div>
    </div>
    {cards}
    <div style="text-align:center;padding:24px 0 8px;font-size:12px;color:#bbb;line-height:2;">
      来源：{FOOTER_SOURCES}<br><br>
      由 AWS Lambda + SES 自动发送
    </div>
  </div>
</body>
</html>"""

# ── 入口 ──────────────────────────────────────────────────────────────────────

def lambda_handler(event, context):
    mode     = event.get("mode", "daily")   # "daily" | "weekly"
    is_weekly = mode == "weekly"
    max_per_feed = 10 if is_weekly else 5

    date_str = datetime.now().strftime("%Y年%m月%d日")
    week_str = datetime.now().strftime("第%W周")

    print(f"模式: {mode}，开始抓取...")
    items = fetch_news(max_per_feed=max_per_feed)
    print(f"获取 {len(items)} 条，去重过滤...")
    items = filter_sent(items)
    print(f"过滤后剩余 {len(items)} 条，调用 Kimi...")
    items = translate_and_summarize(items, mode=mode)

    if not items:
        print("ERROR: 无有效文章，跳过发送")
        return {"statusCode": 500, "body": "no items"}

    print("构建邮件并发送...")
    body_html = build_html(items, date_str, mode=mode)
    subject   = (f"AI 周报 · {week_str} {date_str} | 本周 {len(items)} 条精选"
                 if is_weekly else
                 f"AI 日报 · {date_str} | 今日 {len(items)} 条精选资讯")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = SENDER
    msg["To"]      = RECIPIENT
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    boto3.client("ses", region_name=SES_REGION).send_raw_email(
        Source=SENDER,
        Destinations=[RECIPIENT],
        RawMessage={"Data": msg.as_string()},
    )

    # 邮件发送成功后才写去重记录
    mark_sent(items)
    print(f"发送成功！共 {len(items)} 条，已写入去重表")
    return {"statusCode": 200, "body": "OK"}

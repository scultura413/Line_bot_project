from __future__ import unicode_literals
#新增
from urllib import parse


from flask import Flask, request, abort, render_template
from linebot.v3 import (
    WebhookHandler
)
from linebot.v3.exceptions import (
    InvalidSignatureError
)
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    TextMessage,
    #新增的import
    QuickReply,
    QuickReplyItem,
    MessageAction
)

from linebot.v3.webhooks import (
    MessageEvent,
    TextMessageContent
)

import requests
import json
import configparser
import os
from openai import OpenAI

app = Flask(__name__)

config = configparser.ConfigParser()
config.read('config.ini')

configuration = Configuration(access_token=config.get('line-bot', 'channel_access_token'))
handler = WebhookHandler(config.get('line-bot', 'channel_secret'))

my_line_id = config.get('line-bot', 'my_line_id')
end_point = config.get('line-bot', 'end_point')
line_login_id = config.get('line-bot', 'line_login_id')
line_login_secret = config.get('line-bot', 'line_login_secret')
my_phone = config.get('line-bot', 'my_phone')
openai_api_key = config.get('openai', 'openai_api_key')
openai_model = config.get('openai', 'openai_model')

def build_home_quick_reply() -> QuickReply:
    return QuickReply(items=[
        QuickReplyItem(action=MessageAction(label="🧪 示範分析", text="__DEMO__")),
        QuickReplyItem(action=MessageAction(label="🧮 評分規則", text="__RULES__")),
        QuickReplyItem(action=MessageAction(label="🧠 分析流程", text="__FLOW__")),
    ])

def render_demo_report() -> str:
    return "\n".join([
        "📌【ESG 新聞風險分析 Demo】",
        "",
        "📰 摘要：企業宣稱推動永續與減碳，但未提供可查證的量化指標。",
        "🎯 主張(Claims)：",
        "1) 已改善能源效率／降低碳排",
        "2) 持續推動環境永續政策",
        "",
        "⚠️ 風險分數：3 / 4（中度風險：需外部驗證）",
        "🔎 理由：",
        "1) 多為定性承諾詞（例如：高度重視、持續推動）",
        "2) 缺乏量化數據、基準年、計算方法或範圍說明",
        "3) 未提及第三方確信（ISAE3000 / AA1000）",
        "",
        "🔗 外部驗證方向：",
        "- 官方/年報：是否公開相關 KPI 或歷史趨勢",
        "- 第三方：是否有查驗/確信聲明或平台資料",
        "- 多方新聞：是否多家引用同一原始來源",
    ])


client = OpenAI(api_key=openai_api_key)

def ask_llm(user_text: str) -> str:
    resp = client.responses.create(
        model=openai_model,
        input=user_text
    )
    return (resp.output_text or "").strip()

@app.route("/", methods=["GET"])
def home():
    return "OK - Flask is running", 200

@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)

    return "OK", 200

@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_text = (event.message.text or "").strip()
    user_id = event.source.user_id  
    reply_text = ""

    # ===== Step C：選單分流 =====
    if user_text == "__DEMO__":
        reply_text = render_demo_report()

    elif user_text == "__RULES__":
        reply_text = "\n".join([
            "📚【評分規則（0-4）】",
            "0：未揭露",
            "1：口號、願景（Soft）",
            "2：具體措施但無數據（Qualitative）",
            "3：量化數據/趨勢（Quantitative）",
            "4：第三方確信（ISAE3000 / AA1000）（Assured）",
        ])

    elif user_text == "__FLOW__":
        reply_text = "\n".join([
            "🧠【分析流程】",
            "1) 接收新聞或聲明文字",
            "2) 抽取主張（Claim）",
            "3) 依揭露品質評分（0-4）",
            "4) 輸出：分數 + 理由 + 外部驗證方向",
            "（Demo 版先固定範例；Live 版再串 LLM）",
        ])

    # ===== 保留你的 hi 邏輯 =====
    elif user_text.lower() == "hi":
        try:
            with ApiClient(configuration) as api_client:
                line_bot_api = MessagingApi(api_client)
                profile = line_bot_api.get_profile(user_id)
                reply_text = f"hi {profile.display_name}"
        except Exception as e:
            reply_text = f"hi（我讀取不到你的名字：{e}）"

    # ===== 其他文字：走原本 LLM =====
    else:
        try:
            reply_text = ask_llm(user_text)
            if not reply_text:
                reply_text = "（我剛剛停頓了一下）"
        except Exception as e:
            reply_text = f"LLM 發生錯誤：{e}"

    # ===== 統一回覆出口 =====
    with ApiClient(configuration) as api_client:
        line_bot_api = MessagingApi(api_client)
        line_bot_api.reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text, quick_reply=build_home_quick_reply())]

            )
        )


@app.route("/sendTextMessageToMe", methods=['POST'])
def sendTextMessageToMe():
    return "OK", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True)


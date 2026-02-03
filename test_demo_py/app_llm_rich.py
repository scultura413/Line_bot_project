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

DEMO_TEXT = """📊【ESG 新聞風險分析 Demo】

📌 摘要：
企業宣稱推動永續減碳政策，但未提供可查證的量化數據或第三方驗證。

📍 主張（Claims）：
1️⃣ 已改善能源效率、降低碳排放  
2️⃣ 持續推動環境永續策略  

⚠️ 風險評分：3 / 4（中度風險）

🔍 判斷原因：
- 多為定性承諾用語（如：高度重視、持續推動）
- 缺乏具體量化數據與歷史趨勢
- 未提供第三方查驗（ISAE3000 / AA1000）

🧭 建議：
補充量化數據或第三方驗證，以降低綠色洗白風險。
"""

RULES_TEXT = """📋【評分規則（0–4 分）】

0️⃣ 未揭露  
1️⃣ 軟性揭露（僅口號／願景）  
2️⃣ 定性揭露（有措施、無數據）  
3️⃣ 定量揭露（有數據、無驗證）  
4️⃣ 第三方確信（ISAE3000 / AA1000）
"""

FLOW_TEXT = """🧠【分析流程】

1️⃣ 接收新聞或聲明文字  
2️⃣ 抽取企業主張（Claims）  
3️⃣ 依揭露品質評分（0–4）  
4️⃣ 輸出：分數＋理由＋驗證建議  

📌 Demo 版為固定範例  
"""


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
    # ===== 基本資料 =====
    raw_text = event.message.text or ""
    user_text = raw_text.strip().replace("\u3000", " ")  # \u3000 = 全形空白
    user_id = event.source.user_id

    # 讓判斷更穩：做一份小寫版
    user_text_lower = user_text.lower()

    # ===== Step C：選單分流（穩定 Demo 版）=====
    if ("__DEMO__" in user_text) or ("_DEMO_" in user_text):
        reply_text = DEMO_TEXT

    elif ("__RULES__" in user_text) or ("_RULES_" in user_text):
        reply_text = RULES_TEXT

    elif ("__FLOW__" in user_text) or ("_FLOW_" in user_text):
        reply_text = FLOW_TEXT

    # ===== 保留你的 hi 邏輯 =====
    elif user_text_lower == "hi":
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
                messages=[TextMessage(text=reply_text)]
            )
        )


@app.route("/sendTextMessageToMe", methods=['POST'])
def sendTextMessageToMe():
    return "OK", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True)


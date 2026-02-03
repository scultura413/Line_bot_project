import configparser
from flask import Flask, request, abort
from openai import OpenAI

# 核心 LINE SDK 導入 (統一使用最新版 v3 邏輯)
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi, ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# 導入你已經測通的資料庫工具
from db_servicer_local import get_company_reports
from linebot.models import TextSendMessage
from db_servicer_local import get_company_reports

app = Flask(__name__)

# --- 設定與初始化 ---
config = configparser.ConfigParser()
config.read('config.ini', encoding='utf-8')

configuration = Configuration(access_token=config.get('line-bot', 'channel_access_token'))
handler = WebhookHandler(config.get('line-bot', 'channel_secret'))
api_client = ApiClient(configuration)
line_bot_api = MessagingApi(api_client)

client = OpenAI(api_key=config.get('openai', 'openai_api_key'))
openai_model = config.get('openai', 'openai_model')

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
    user_text = event.message.text.strip()
    
    # 需求 A: 攔截 Rich Menu 的長文字，消除暗號，引導輸入
    # 這裡的判斷要精準對接你在 LINE 後台設定的「文字內容」
    if "ESG 新聞風險分析 Demo" in user_text:
        reply_msg = "請輸入公司或是股票代號"
        line_bot_api.reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_msg)]
            )
        )
        return

    # 需求 B: 當使用者真的輸入代號時 (如 1102)，才啟動搬資料流程
    if user_text.isdigit():
        reports = get_company_reports(user_text) # 搬出 26 筆資料
        
        if reports:
            # 找到資料，回覆專業頭部訊息
            reply_content = (
                f"🚀 【ESG 稽核系統啟動】\n"
                f"----------------------\n"
                f"🏢 目標企業代號：{user_text}\n"
                f"📊 數據狀態：成功調閱 {len(reports)} 筆 ESG 報告\n\n"
                f"💡 最新聲明預覽：\n{reports[0]['report_claim'][:50]}..."
            )
        else:
            reply_content = f"❌ 找不到代號 {user_text} 的資料。"

        line_bot_api.reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_content)]
            )
        )

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True)
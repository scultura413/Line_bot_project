import os
from dotenv import load_dotenv
from flask import Flask, request, abort

from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi,
    ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# ✅ 正確匯入（你原本寫成 db_servicer_local / 檔名拼錯會直接失效）
# 目前 A 階段先不使用 DB，但先保留匯入，避免你下一階段再改一次
try:
    from db_service_local import get_company_reports
except Exception as e:
    get_company_reports = None
    print(f"⚠️ DB 模組匯入失敗（A 階段不影響）：{e}")

# =========================
# 0) 基礎設定
# =========================
app = Flask(__name__)

# 載入 .env（請確保 .env 跟此檔同層，或你從同層執行）
load_dotenv()

LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "").strip()

def require_env():
    missing = []
    if not LINE_CHANNEL_ACCESS_TOKEN:
        missing.append("LINE_CHANNEL_ACCESS_TOKEN")
    if not LINE_CHANNEL_SECRET:
        missing.append("LINE_CHANNEL_SECRET")

    if missing:
        raise RuntimeError(
            "❌ .env 缺少必要設定："
            + ", ".join(missing)
            + "\n請確認：\n"
            + "1) 你有建立 .env（不是 .env.example）\n"
            + "2) .env 跟你執行 python 的工作目錄同一層\n"
            + "3) 內容沒有多餘引號或空白\n"
        )
    
require_env()

configuration = Configuration(access_token=LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)
api_client = ApiClient(configuration)
line_bot_api = MessagingApi(api_client)


# Session：記住使用者目前鎖定公司（A 做到可鎖定）
user_sessions = {}

def normalize(text: str) -> str:
    """把空白清掉，避免 Rich Menu 文案空格差異造成比對失敗"""
    return (text or "").strip().replace(" ", "")

# 1) Callback
@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)

    return "OK", 200

# 2) Message Handler
@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_id = event.source.user_id
    text = event.message.text
    norm = normalize(text)

    # ✅ Debug：你要查「到底收到什麼字」時，這行超有用
    print("收到訊息：", repr(text), " / norm:", repr(norm))

    # A：企業 ESG 分析（先做到必定回覆）
    # Rich Menu A 送的是：🔍【企業 ESG 分析】
    if "企業ESG分析" in norm or "開始分析" in norm:
        user_sessions[user_id] = "WAITING_CODE"
        reply = (
            "✅ A 已成功觸發！\n"
            "請輸入公司代碼或公司名稱（例如：1102 或 亞泥）"
        )
        send_reply(event, reply)
        return
    
    # A 的下一步：輸入公司代碼（先做到鎖定）
    if user_sessions.get(user_id) == "WAITING_CODE":
        # 目前先照你原本的 demo：只支援 1102 亞泥
        if norm in ["1102", "亞泥", "亞洲水泥", "亞洲水泥股份有限公司"]:
            user_sessions[user_id] = "1102"
            send_reply(event, "✅ 已鎖定：1102（亞泥）\n請點選 B（風險）或 C（動態）")
        else:
            send_reply(event, "❌ 目前 demo 僅支援：1102 / 亞泥\n請重新輸入。")
        return

    # 其他訊息：先不回（避免亂回）
    return

# 3) Reply helper
def send_reply(event, text: str):
    line_bot_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[TextMessage(text=text)]
        )
    )
if __name__ == "__main__":
    # 你原本用 5000，我保留
    app.run(host="0.0.0.0", port=5000, debug=True)

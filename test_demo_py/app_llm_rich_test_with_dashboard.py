import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from dotenv import load_dotenv
from flask import Flask, request, abort

from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi,
    ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# 0) 載入環境變數
load_dotenv()

LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "").strip()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

# 可選：指定用哪家（openai / gemini / auto）
# auto：有 openai 先用 openai，沒有才用 gemini
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "auto").strip().lower()

# Dashboard 網址（本機第二通道/或 ngrok）
# 例：http://127.0.0.1:5001/  或 https://xxxx.ngrok-free.app/
DASHBOARD_BASE_URL = os.getenv("DASHBOARD_BASE_URL", "http://127.0.0.1:5001/").strip()

# 1) 嘗試匯入 DB 函式（缺少也不會讓 A 爆炸）
get_company_reports = None
get_company_updates = None

try:
    from db_service_local import get_company_reports as _get_company_reports  # type: ignore
    get_company_reports = _get_company_reports
except Exception as e:
    print(f"⚠️ 匯入 get_company_reports 失敗：{e}")

try:
    from db_service_local import get_company_updates as _get_company_updates  # type: ignore
    get_company_updates = _get_company_updates
except Exception as e:
    # C 的資料介面可先沒有，但主程式仍可保底回覆
    print(f"⚠️ 匯入 get_company_updates 失敗（C 仍可保底回覆）：{e}")

# 2) Flask / LINE 初始化
app = Flask(__name__)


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

# 3) Session（每個使用者的狀態）
user_sessions: Dict[str, Dict[str, Any]] = {}


def normalize(text: str) -> str:
    return (text or "").strip().replace(" ", "")

def is_trigger_a(norm: str) -> bool:
    return ("企業ESG分析" in norm) or ("開始分析" in norm)

def is_trigger_b(norm: str) -> bool:
    return ("ESG風險" in norm) or ("風險分析" in norm) or ("風險快覽" in norm)

def is_trigger_c(norm: str) -> bool:
    return ("最新消息" in norm) or ("企業最新消息" in norm) or ("動態" in norm)

def is_trigger_d(norm: str) -> bool:
    # 你 Rich Menu 的那格，如果是 message action，通常會送出這種文字
    # 這裡用「包含」來容錯，避免你改 icon 文案就炸掉
    return ("Dashboard" in norm) or ("看詳細" in norm) or ("看詳細Dashboard" in norm) or ("詳細儀表板" in norm)


def is_choice_number(norm: str) -> Optional[int]:
    m = re.fullmatch(r"[1-9]", norm)
    if not m:
        return None
    return int(norm)


def build_dashboard_url(company_id: str) -> str:
    base = (DASHBOARD_BASE_URL or "http://127.0.0.1:5001/").strip()
    # 保證尾巴只有一個 /
    base = base.rstrip("/") + "/"
    qs = urlencode({"company": company_id})
    # 先走你們目前討論的「5001 主頁帶 company 參數」
    return f"{base}?{qs}"


def build_dashboard_message(company_id: str, company_name: str) -> str:
    url = build_dashboard_url(company_id)
    # LINE 只要看到純網址就會變可點連結；不要用 markdown
    return (
        f"📊【{company_name} Dashboard】\n"
        f"{url}\n"
        "（提示：若你用 ngrok，請把 .env 的 DASHBOARD_BASE_URL 換成 ngrok 網址）"
    )


# 4) OpenAI 摘要（B / C 可共用）
def summarize_with_openai(prompt: str) -> Optional[str]:
    if not OPENAI_API_KEY:
        return None
    try:
        # 新版 openai 套件（openai>=1.x）
        from openai import OpenAI  # type: ignore

        client = OpenAI(api_key=OPENAI_API_KEY)
        resp = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": "你是嚴謹的ESG分析助理，輸出需精簡、條列、避免浮誇。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
        text = resp.choices[0].message.content or ""
        return text.strip()
    except Exception as e:
        print(f"⚠️ OpenAI 摘要失敗：{e}")
        return None


# 5) Gemini 摘要（B / C 可共用）
def summarize_with_gemini(prompt: str) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None

    try:
        # 新版 Google GenAI SDK
        from google import genai  # type: ignore

        client = genai.Client(api_key=GEMINI_API_KEY)
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[
                "你是嚴謹的ESG分析助理，輸出需精簡、條列、避免浮誇。",
                prompt,
            ],
        )
        text = getattr(resp, "text", "") or ""
        return text.strip()

    except Exception as e:
        print(f"⚠️ Gemini 摘要失敗：{e}")
        return None


# 6) 統一摘要入口：依 env 決定用哪家
def summarize(prompt: str) -> Optional[str]:
    provider = LLM_PROVIDER

    if provider == "openai":
        return summarize_with_openai(prompt)

    if provider == "gemini":
        return summarize_with_gemini(prompt)

    # auto：有 openai 先走 openai，沒有再走 gemini
    out = summarize_with_openai(prompt)
    if out:
        return out
    return summarize_with_gemini(prompt)


# 7) B：把 DB 資料整理成「5~8行」風險快覽（含保底）
def build_b_risk_brief(company_id: str, company_name: str) -> str:
    if not get_company_reports:
        return "⚠️ 目前無法讀取資料庫（DB 模組未載入），請稍後再試。"

    rows = []
    try:
        rows = get_company_reports(company_id) or []
    except Exception as e:
        return f"⚠️ 讀取資料庫失敗：{e}"

    if not rows:
        return (
            f"⚖️【{company_name} ESG風險快覽】\n"
            "• 目前資料庫尚無可用報告資料。\n"
            "• 建議：先由爬蟲/匯入補齊 company_report。\n"
            "• 你也可以先測試 C（最新消息）按鈕。"
        )

    sample = rows[:6]
    bullets = []
    for r in sample:
        esg = r.get("esg_domain") or r.get("ESG領域") or ""
        topic = r.get("sasb_topic") or r.get("SASB細項") or r.get("topic") or ""
        claim = r.get("report_claim") or r.get("聲稱") or ""
        evidence = r.get("external_evidence") or r.get("新聞/官方資料") or ""
        risk = r.get("risk_score") or r.get("風險評分") or ""
        bullets.append(f"- ({esg}/{topic}) claim:{claim} evidence:{evidence} risk:{risk}")

    prompt = (
        f"公司：{company_id} {company_name}\n"
        "以下是資料庫中的ESG相關片段，請你整理成【企業 ESG風險快覽】。\n"
        "規則：\n"
        "1) 用繁體中文\n"
        "2) 輸出 5~8 行，以 '• ' 條列\n"
        "3) 必須包含：一行總結、以及一行風險評分（若素材沒有分數就用 '資料不足'）\n"
        "4) 內容要像 demo 用：精簡、可讀、可直接貼到 LINE\n\n"
        "素材：\n" + "\n".join(bullets)
    )

    llm = summarize(prompt)
    if llm:
        if "【" not in llm[:20]:
            llm = f"⚖️【{company_name} ESG風險快覽】\n" + llm
        return llm

    risk_score = None
    for r in sample:
        v = r.get("risk_score") or r.get("風險評分")
        if v is not None and str(v).strip() != "":
            risk_score = v
            break

    return (
        f"⚖️【{company_name} ESG風險快覽】\n"
        "• 已取得資料庫報告片段，摘要模式：保底（未呼叫 LLM）。\n"
        f"• 片段數：{len(rows)}（取樣 {len(sample)}）\n"
        f"• 風險評分：{risk_score if risk_score is not None else '資料不足'}\n"
        "• 建議：補齊外部佐證/時間欄位，可提升可解釋性。\n"
        "• 可繼續點 C 查看最新消息。"
    )


# 8) C：最新消息列表 + 回覆數字看詳情（空資料也要回）
def build_c_updates_list(company_id: str, company_name: str, updates: List[Dict[str, Any]]) -> str:
    header = f"📢 {company_name}最新消息（更新至 2026/01）"
    if not updates:
        return (
            f"{header}\n"
            "• 目前資料庫尚無『最新消息』資料。\n"
            "• 你可以先由爬蟲/匯入建立 company_news 表，或先用 B 看風險快覽。"
        )

    lines = [header]
    for idx, u in enumerate(updates[:4], start=1):
        title = str(u.get("title") or "動態").strip()
        date = str(u.get("date") or "").strip()
        title = title.replace("\n", " ")
        if len(title) > 22:
            title = title[:22] + "…"
        suffix = f" - {date}" if date else ""
        lines.append(f"▶ {idx}. {title}{suffix}（回覆 {idx} 查看詳情）")
    return "\n".join(lines)


def build_c_update_detail(company_name: str, chosen: Dict[str, Any], idx: int) -> str:
    title = str(chosen.get("title") or "動態").strip()
    date = str(chosen.get("date") or "").strip()
    content = str(chosen.get("content") or "").strip()
    url = str(chosen.get("url") or "").strip()

    if len(content) > 600:
        content = content[:600] + "…"

    msg = [f"📌【{company_name} 最新消息 #{idx}】"]
    if date:
        msg.append(f"日期：{date}")
    msg.append(f"標題：{title}")
    if content:
        msg.append("\n內容摘要：\n" + content)
    if url:
        msg.append("\n更多連結：\n" + url)
    return "\n".join(msg)


# 9) Callback
@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)

    return "OK", 200


# 10) Message Handler
@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_id = event.source.user_id
    text = event.message.text
    norm = normalize(text)

    print("收到訊息：", repr(text), " / norm:", repr(norm))

    sess = user_sessions.get(user_id, {})

    # (0) 若正在等使用者輸入「選擇編號」看 C 詳情
    if sess.get("awaiting_update_choice"):
        choice = is_choice_number(norm)
        if choice is not None:
            updates = sess.get("last_updates") or []
            if 1 <= choice <= len(updates):
                detail = build_c_update_detail(sess.get("company_name", "公司"), updates[choice - 1], choice)
                send_reply(event, detail)
            else:
                send_reply(event, "❌ 編號超出範圍，請回覆 1~4")
            return

    # (A) 開始分析
    if is_trigger_a(norm):
        user_sessions[user_id] = {"state": "WAITING_CODE"}
        send_reply(
            event,
            "✅ A 已成功觸發！\n"
            "請輸入公司代碼或公司名稱（例如：1102 或 亞泥）"
        )
        return

    # (A2) 等公司代碼
    if sess.get("state") == "WAITING_CODE":
        if norm in ["1102", "亞泥", "亞洲水泥", "亞洲水泥股份有限公司"]:
            user_sessions[user_id] = {
                "state": "LOCKED",
                "company_input": norm,
                "company_id": "1102",
                "company_name": "亞泥",
                "awaiting_update_choice": False,
                "last_updates": []
            }
            send_reply(event, "✅ 已鎖定：1102（亞泥）\n請點選 B（風險）或 C（最新消息）或 D（Dashboard）")
        else:
            send_reply(event, "❌ 目前 demo 僅支援：1102 / 亞泥\n請重新輸入。")
        return

    # 需要先鎖定公司才可做 B / C / D
    if sess.get("state") != "LOCKED":
        if is_trigger_b(norm) or is_trigger_c(norm) or is_trigger_d(norm):
            send_reply(event, "⚠️ 請先點 A（開始分析）並輸入公司代碼/名稱完成鎖定。")
        return

    company_id = sess.get("company_id", "1102")
    company_name = sess.get("company_name", "亞泥")

    # (D) Dashboard 連結
    if is_trigger_d(norm):
        sess["awaiting_update_choice"] = False
        user_sessions[user_id] = sess
        send_reply(event, build_dashboard_message(company_id, company_name))
        return

    # (B) 風險分析
    if is_trigger_b(norm):
        brief = build_b_risk_brief(company_id, company_name)
        sess["awaiting_update_choice"] = False
        user_sessions[user_id] = sess
        send_reply(event, brief)
        return

    # (C) 最新消息（列表）
    if is_trigger_c(norm):
        updates: List[Dict[str, Any]] = []
        if get_company_updates:
            try:
                updates = get_company_updates(company_id, 4) or []
                if not isinstance(updates, list):
                    updates = []
            except Exception as e:
                print(f"⚠️ 取得最新消息失敗：{e}")
                updates = []

        sess["last_updates"] = updates[:4]
        sess["awaiting_update_choice"] = True if updates else False
        user_sessions[user_id] = sess

        msg = build_c_updates_list(company_id, company_name, updates)
        send_reply(event, msg)
        return

    return


# 11) Reply helper
def send_reply(event, text: str):
    line_bot_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[TextMessage(text=text)]
        )
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

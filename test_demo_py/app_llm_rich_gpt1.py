"""app_llm_rich_menu_v3.py

LINE Bot Rich Menu (A~F) - 改良版流程

你剛遇到的問題核心：
- Rich Menu 的「文字」動作送出的字串，常常會跟程式裡的 A_LABEL 不完全一致（emoji、括號、空白）。
- 你希望的 UX：
  A = 先「設定公司」(輸入公司/代號) → 設好後提示使用者再按 B/C/E 去查。
  B/C/E = 若已設定公司，直接查；若沒設定公司，才要求輸入公司。
  F = 使用說明
  D = 連結（通常由 LINE 後台直接開網址；程式也保留回傳連結的能力）

此版：
- trigger 比對更寬鬆：支援 emoji / 無 emoji、括號/無括號、也支援直接輸入 A/B/C/D/E/F。
- 狀態機重整：新增 WAIT_COMPANY_SET（A 專用）。
- 支援「重置」清狀態。

⚠️ user_state/user_last_company 仍是記憶體暫存（重啟會清空）。
"""

import os
import re
import configparser
from typing import Dict, Optional, Tuple

from flask import Flask, request, abort

# OpenAI (可選)
from openai import OpenAI

# LINE SDK v3
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi, ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# 你已測通的 DB service
from db_servicer_local import get_company_reports


# -----------------------------
# App / Config
# -----------------------------
app = Flask(__name__)

config = configparser.ConfigParser()
config.read("config.ini", encoding="utf-8")

CHANNEL_ACCESS_TOKEN = config.get("line-bot", "channel_access_token")
CHANNEL_SECRET = config.get("line-bot", "channel_secret")

OPENAI_API_KEY = config.get("openai", "openai_api_key", fallback="")
OPENAI_MODEL = config.get("openai", "openai_model", fallback="gpt-4.1-mini")
LLM_ENABLED = config.getboolean("openai", "enabled", fallback=False) and bool(OPENAI_API_KEY)

DASHBOARD_URL = config.get(
    "app",
    "dashboard_url",
    fallback=os.getenv("DASHBOARD_URL", "https://www.google.com"),
)

configuration = Configuration(access_token=CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(CHANNEL_SECRET)
api_client = ApiClient(configuration)
line_bot_api = MessagingApi(api_client)

openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None


# -----------------------------
# Triggers (你在 LINE 後台「文字」動作要填的字)
# 建議：就照你現在已設定的那串，不要常改。
# 但程式這裡也做了「容錯」，所以不小心少個括號/emoji 也不會死。
# -----------------------------
A_LABEL = "🔎【企業ESG分析】"        # A：設定公司
B_LABEL = "⚖️【企業ESG風險分析】"   # B：風險分析
C_LABEL = "📰【最新消息】"         # C：最新消息
E_LABEL = "🏭【公司資訊】"         # E：公司資訊
F_LABEL = "📘【使用說明】"         # F：使用說明

RESET_WORDS = {"reset", "重置", "取消", "清除", "清除狀態"}


# -----------------------------
# State machine
# -----------------------------
class Mode:
    IDLE = "IDLE"
    WAIT_COMPANY_SET = "WAIT_COMPANY_SET"   # A：只負責設定公司
    WAIT_COMPANY_FOR_B = "WAIT_COMPANY_FOR_B"
    WAIT_COMPANY_FOR_C = "WAIT_COMPANY_FOR_C"
    WAIT_COMPANY_FOR_E = "WAIT_COMPANY_FOR_E"


user_state: Dict[str, str] = {}
user_last_company: Dict[str, str] = {}


# -----------------------------
# Helpers
# -----------------------------
def _norm(text: str) -> str:
    """移除空白、常見括號符號，讓比對更穩。"""
    if not text:
        return ""
    t = re.sub(r"\s+", "", text)
    t = t.replace("[", "").replace("]", "")
    t = t.replace("【", "").replace("】", "")
    t = t.replace("（", "").replace("）", "")
    t = t.replace("(", "").replace(")", "")
    return t


def _contains(hay: str, needle: str) -> bool:
    return _norm(needle) != "" and _norm(needle) in _norm(hay)


def get_trigger(user_text: str) -> Optional[str]:
    """把使用者訊息判斷成 A/B/C/D/E/F 或 None。

    1) 直接輸入 A/B/C/D/E/F（大小寫）
    2) Rich menu 傳來的文字：用 contains 容錯比對
    """
    t = (user_text or "").strip()
    if not t:
        return None

    # 1) 單字母指令
    if re.fullmatch(r"[A-Fa-f]", t):
        return t.upper()

    # 2) menu 文字容錯
    if _contains(t, A_LABEL) or _contains(t, "企業ESG分析"):
        return "A"
    if _contains(t, B_LABEL) or _contains(t, "企業ESG風險分析") or _contains(t, "風險分析"):
        return "B"
    if _contains(t, C_LABEL) or _contains(t, "最新消息"):
        return "C"
    if _contains(t, E_LABEL) or _contains(t, "公司資訊"):
        return "E"
    if _contains(t, F_LABEL) or _contains(t, "使用說明"):
        return "F"

    # D 是連結型動作，通常不會進到 webhook（因為 LINE 會直接開網址）
    # 但如果你哪天把 D 改成「文字」，也可加在這裡
    if _contains(t, "Dashboard"):
        return "D"

    return None


def parse_company_input(text: str) -> Tuple[Optional[str], Optional[str]]:
    """例：'1102 亞泥' -> ('1102', '亞泥')"""
    s = (text or "").strip()
    if not s:
        return None, None

    m = re.search(r"\b(\d{4,6})\b", s)
    code = m.group(1) if m else None
    name = re.sub(r"\b\d{4,6}\b", "", s).strip() or None
    if name:
        name = re.sub(r"[\s\-_/]+", " ", name).strip() or None
    return code, name


def choose_company_key(code: Optional[str], name: Optional[str]) -> Optional[str]:
    return code or name


def reply_text(event, text: str) -> None:
    line_bot_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[TextMessage(text=text)],
        )
    )


def fetch_first_report(company_key: str) -> Optional[dict]:
    reports = get_company_reports(company_key)
    if not reports:
        return None
    return reports[0]


def llm_summarize(claim: str, purpose: str) -> str:
    """purpose: B/C 用不同角度，其餘當一般摘要。"""
    if not claim:
        return ""

    if not (LLM_ENABLED and openai_client):
        # 不開 LLM 就先截斷當 demo
        return claim[:220] + ("..." if len(claim) > 220 else "")

    system = "你是ESG/永續資訊摘要助手。只根據輸入內容整理重點，不要杜撰外部事實。"

    if purpose == "B":
        user = (
            "請將以下內容整理成：\n"
            "1) 一句話重點\n"
            "2) 2~4點可能的風險/疑點（中性語氣）\n"
            "3) 建議查核的外部證據方向（2點）\n\n"
            f"內容：\n{claim}"
        )
    elif purpose == "C":
        user = (
            "請將以下內容整理成：\n"
            "1) 3點重點\n"
            "2) 可被外部資料驗證的關鍵詞（3個）\n\n"
            f"內容：\n{claim}"
        )
    else:
        user = (
            "請將以下內容整理成：\n"
            "1) 3點重點條列\n"
            "2) 涉及的衡量指標/數據（若有）\n\n"
            f"內容：\n{claim}"
        )

    resp = openai_client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        temperature=0.2,
    )
    return resp.choices[0].message.content.strip()


def menu_hint_text(company_key: Optional[str] = None) -> str:
    base = "請點選 Rich Menu 功能（A/B/C/D/E/F），或輸入「使用說明」。"
    if company_key:
        return (
            f"✅ 已設定公司：{company_key}\n"
            "接下來請按：\n"
            "- ⚖️【企業ESG風險分析】(B)\n"
            "- 📰【最新消息】(C)\n"
            "- 🏭【公司資訊】(E)\n\n"
            + base
        )
    return base


# -----------------------------
# Webhook
# -----------------------------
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
    user_id = getattr(event.source, "user_id", None) or "UNKNOWN"
    user_text = (event.message.text or "").strip()

    # 0) reset
    if user_text in RESET_WORDS:
        user_state[user_id] = Mode.IDLE
        user_last_company.pop(user_id, None)
        return reply_text(event, "✅ 已重置流程。請從 Rich Menu 重新選擇功能。")

    trig = get_trigger(user_text)

    # 1) F：使用說明
    if trig == "F":
        user_state[user_id] = Mode.IDLE
        msg = (
            "📘【使用說明】\n"
            "1) 先按 🔎【企業ESG分析】(A) 來設定公司\n"
            "2) 輸入公司名稱或股票代號（例：1102 亞泥）\n"
            "3) 設定後再按 B/C/E 取得不同查詢結果\n"
            "4) 若流程卡住，輸入「重置」即可清除狀態\n\n"
            f"🔗 Dashboard：{DASHBOARD_URL}"
        )
        return reply_text(event, msg)

    # 2) D：如果你把 D 改成文字觸發，這裡也能回連結
    if trig == "D":
        user_state[user_id] = Mode.IDLE
        return reply_text(event, f"🔗 Dashboard：{DASHBOARD_URL}")

    # 3) A：只負責設定公司
    if trig == "A":
        user_state[user_id] = Mode.WAIT_COMPANY_SET
        return reply_text(event, "🔎【企業ESG分析】請輸入公司名稱或股票代號（例：1102 亞泥）")

    # 4) B/C/E：若已設定公司，直接查；沒有就要求輸入公司
    if trig in {"B", "C", "E"}:
        company_key = user_last_company.get(user_id)
        if company_key:
            # 直接跑
            report = fetch_first_report(company_key)
            if not report:
                user_state[user_id] = Mode.IDLE
                return reply_text(event, f"❌ 找不到 {company_key} 的測試資料。")

            claim = str(report.get("report_claim", "")).strip()
            if not claim:
                user_state[user_id] = Mode.IDLE
                return reply_text(event, f"⚠️ {company_key} 有資料，但 report_claim 欄位為空。")

            if trig == "B":
                summary = llm_summarize(claim, "B")
                return reply_text(event, f"⚖️【企業ESG風險分析】({company_key})\n\n{summary}\n\n{menu_hint_text(company_key)}")

            if trig == "C":
                summary = llm_summarize(claim, "C")
                return reply_text(event, f"📰【最新消息】({company_key})\n\n{summary}\n\n{menu_hint_text(company_key)}")

            # E
            msg = (
                f"🏭【公司資訊】({company_key})\n"
                "（目前為測試版/placeholder）\n"
                f"- 最近一筆ESG聲稱摘要：{claim[:90]}{'...' if len(claim) > 90 else ''}\n\n"
                "TODO：改成查公司基本資料欄位（產業、官網、統編等）。\n\n"
                + menu_hint_text(company_key)
            )
            return reply_text(event, msg)

        # 沒有已設定公司 → 進入等待
        if trig == "B":
            user_state[user_id] = Mode.WAIT_COMPANY_FOR_B
            return reply_text(event, "⚖️【企業ESG風險分析】請先輸入公司名稱或股票代號（例：1102 亞泥）")
        if trig == "C":
            user_state[user_id] = Mode.WAIT_COMPANY_FOR_C
            return reply_text(event, "📰【最新消息】請先輸入公司名稱或股票代號（例：1102 亞泥）")
        user_state[user_id] = Mode.WAIT_COMPANY_FOR_E
        return reply_text(event, "🏭【公司資訊】請先輸入公司名稱或股票代號（例：1102 亞泥）")

    # 5) 非觸發 → 依狀態解析（公司輸入）
    mode = user_state.get(user_id, Mode.IDLE)

    if mode == Mode.IDLE:
        # 這裡就是你現在遇到的「按 A 沒被辨識」時會看到的訊息
        return reply_text(event, menu_hint_text(user_last_company.get(user_id)))

    code, name = parse_company_input(user_text)
    company_key = choose_company_key(code, name)

    if not company_key:
        return reply_text(event, "我沒有讀到公司名稱或股票代號喔，請再輸入一次（例：1102 亞泥）")

    # A：設定公司（不立刻查）
    if mode == Mode.WAIT_COMPANY_SET:
        user_last_company[user_id] = company_key
        user_state[user_id] = Mode.IDLE
        return reply_text(event, menu_hint_text(company_key))

    # B/C/E：輸入公司後立刻查
    user_last_company[user_id] = company_key
    report = fetch_first_report(company_key)
    if not report:
        user_state[user_id] = Mode.IDLE
        return reply_text(event, f"❌ 找不到 {company_key} 的測試資料。\n\n{menu_hint_text(company_key)}")

    claim = str(report.get("report_claim", "")).strip()
    if not claim:
        user_state[user_id] = Mode.IDLE
        return reply_text(event, f"⚠️ {company_key} 有資料，但 report_claim 欄位為空。\n\n{menu_hint_text(company_key)}")

    if mode == Mode.WAIT_COMPANY_FOR_B:
        user_state[user_id] = Mode.IDLE
        summary = llm_summarize(claim, "B")
        return reply_text(event, f"⚖️【企業ESG風險分析】({company_key})\n\n{summary}\n\n{menu_hint_text(company_key)}")

    if mode == Mode.WAIT_COMPANY_FOR_C:
        user_state[user_id] = Mode.IDLE
        summary = llm_summarize(claim, "C")
        return reply_text(event, f"📰【最新消息】({company_key})\n\n{summary}\n\n{menu_hint_text(company_key)}")

    if mode == Mode.WAIT_COMPANY_FOR_E:
        user_state[user_id] = Mode.IDLE
        msg = (
            f"🏭【公司資訊】({company_key})\n"
            "（目前為測試版/placeholder）\n"
            f"- 最近一筆ESG聲稱摘要：{claim[:90]}{'...' if len(claim) > 90 else ''}\n\n"
            "TODO：改成查公司基本資料欄位（產業、官網、統編等）。\n\n"
            + menu_hint_text(company_key)
        )
        return reply_text(event, msg)

    # fallback
    user_state[user_id] = Mode.IDLE
    return reply_text(event, "流程狀態異常，已自動重置。請重新點選功能。")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True)

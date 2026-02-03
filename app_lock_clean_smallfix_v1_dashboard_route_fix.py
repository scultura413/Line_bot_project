import os
import re
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from flask import Flask, request, abort
from flask import render_template_string
from flask import render_template
from flask import jsonify

from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    TextMessage,
    QuickReply,
    QuickReplyItem,
    PostbackAction,
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent, PostbackEvent


# =========================
#  設定 / Env
# =========================
load_dotenv()

LINE_CHANNEL_ACCESS_TOKEN = (os.getenv("LINE_CHANNEL_ACCESS_TOKEN") or "").strip()
LINE_CHANNEL_SECRET = (os.getenv("LINE_CHANNEL_SECRET") or "").strip()

DB_HOST = (os.getenv("DB_HOST") or "127.0.0.1").strip()
DB_PORT = int((os.getenv("DB_PORT") or "3306").strip())
DB_USER = (os.getenv("DB_USER") or "root").strip()
DB_PASSWORD = (os.getenv("DB_PASSWORD") or "").strip()
DB_NAME = (os.getenv("DB_NAME") or "").strip()

DB_TABLE_COMPANY = (os.getenv("DB_TABLE_COMPANY") or "company").strip()

# company 表欄位
DB_COL_COMPANY_ID = (os.getenv("DB_COL_COMPANY_ID") or "ESG_id").strip()
DB_COL_COMPANY_CODE = (os.getenv("DB_COL_COMPANY_CODE") or "company_code").strip()
DB_COL_COMPANY_NAME = (os.getenv("DB_COL_COMPANY_NAME") or "company_name").strip()

# ✅ 年份 / 分數都在 company 表
DB_COL_REPORT_YEAR = (os.getenv("DB_COL_REPORT_YEAR") or "Report_year").strip()
DB_COL_TOTAL_SCORE = (os.getenv("DB_COL_TOTAL_SCORE") or "total_score").strip()

# 相容舊寫法（如果有人還留著舊 key，不影響）
#（不使用 esg_score，但保留讀取避免 KeyError）
_ = os.getenv("DB_TABLE_SCORE")
_ = os.getenv("DB_COL_SCORE_YEAR")
_ = os.getenv("DB_COL_SCORE_TOTAL")

PORT = int((os.getenv("PORT") or "5000").strip())

# alias map（可自行擴充）
ALIAS_MAP = {
    "亞泥": "亞洲水泥",
    "台積": "台積電",
    "中鋼": "中國鋼鐵",
    "聯發": "聯發科",
}

def require_env() -> None:
    missing = []
    if not LINE_CHANNEL_ACCESS_TOKEN:
        missing.append("LINE_CHANNEL_ACCESS_TOKEN")
    if not LINE_CHANNEL_SECRET:
        missing.append("LINE_CHANNEL_SECRET")
    if not DB_NAME:
        missing.append("DB_NAME")
    if missing:
        raise RuntimeError("❌ .env 缺少必要設定：" + ", ".join(missing))

require_env()

# =========================
#  Flask / LINE init
# =========================
app = Flask(__name__)
configuration = Configuration(access_token=LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)
api_client = ApiClient(configuration)
line_bot_api = MessagingApi(api_client)

# =========================
#  Session（記憶鎖定公司）
# =========================
# state: IDLE | WAITING_COMPANY | LOCKED
user_sessions: Dict[str, Dict[str, Any]] = {}

def normalize(text: str) -> str:
    return (text or "").strip().replace(" ", "")

def is_trigger_a(norm: str) -> bool:
    return ("企業ESG查詢" in norm) or ("鎖定查詢" in norm) or (norm.upper() == "A")

def looks_like_company_input(norm: str) -> bool:
    return bool(re.fullmatch(r"\d{4}", norm)) or (len(norm) >= 2)

# =========================
#  DB helpers
# =========================
def _get_db_conn():
    """Try pymysql first; fallback to mysql.connector."""
    try:
        import pymysql  # type: ignore
        return pymysql.connect(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
        )
    except Exception:
        import mysql.connector  # type: ignore
        return mysql.connector.connect(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
        )

def _fetchone(conn, sql: str, params: tuple):
    try:
        cur = conn.cursor(dictionary=True)  # mysql-connector
    except TypeError:
        cur = conn.cursor()  # pymysql DictCursor already
    cur.execute(sql, params)
    return cur.fetchone()

def _fetchall(conn, sql: str, params: tuple):
    try:
        cur = conn.cursor(dictionary=True)
    except TypeError:
        cur = conn.cursor()
    cur.execute(sql, params)
    return cur.fetchall() or []

def db_find_company_by_code(code4: str) -> Optional[Dict[str, Any]]:
    # ✅ company 表可能同一家公司多年份多列，所以用 GROUP BY / MIN 取一筆名稱
    sql = (
        f"SELECT {DB_COL_COMPANY_CODE} AS company_code, "
        f"MIN({DB_COL_COMPANY_NAME}) AS company_name "
        f"FROM {DB_TABLE_COMPANY} "
        f"WHERE {DB_COL_COMPANY_CODE}=%s "
        f"GROUP BY {DB_COL_COMPANY_CODE} "
        f"LIMIT 1"
    )
    try:
        conn = _get_db_conn()
        try:
            row = _fetchone(conn, sql, (code4,))
            if not row:
                return None
            return {"company_code": str(row.get("company_code") or ""), "company_name": str(row.get("company_name") or "")}
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️ DB 查詢失敗（company by code）：{e}")
        return None

def db_search_companies_by_name(name_kw: str, limit: int = 5) -> List[Dict[str, str]]:
    sql = (
        f"SELECT {DB_COL_COMPANY_CODE} AS company_code, "
        f"MIN({DB_COL_COMPANY_NAME}) AS company_name "
        f"FROM {DB_TABLE_COMPANY} "
        f"WHERE {DB_COL_COMPANY_NAME} LIKE %s "
        f"GROUP BY {DB_COL_COMPANY_CODE} "
        f"ORDER BY {DB_COL_COMPANY_CODE} ASC "
        f"LIMIT {int(limit)}"
    )
    try:
        conn = _get_db_conn()
        try:
            rows = _fetchall(conn, sql, (f"%{name_kw}%",))
            out: List[Dict[str, str]] = []
            for r in rows:
                out.append({
                    "company_code": str(r.get("company_code") or ""),
                    "company_name": str(r.get("company_name") or ""),
                })
            return out
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️ DB 查詢失敗（company by name）：{e}")
        return []

def db_list_years(company_code: str) -> List[int]:
    # ✅ 直接從 company 表抓年份
    sql = (
        f"SELECT DISTINCT {DB_COL_REPORT_YEAR} AS y "
        f"FROM {DB_TABLE_COMPANY} "
        f"WHERE {DB_COL_COMPANY_CODE}=%s "
        f"ORDER BY {DB_COL_REPORT_YEAR} DESC"
    )
    try:
        conn = _get_db_conn()
        try:
            rows = _fetchall(conn, sql, (company_code,))
            years: List[int] = []
            for r in rows:
                y = r.get("y")
                if y is None:
                    continue
                try:
                    years.append(int(y))
                except Exception:
                    pass
            return years
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️ DB 查詢失敗（years）：{e}")
        return []

def db_get_total_score(company_code: str, year: int) -> Optional[float]:
    # ✅ 直接從 company 表抓 total_score
    sql = (
        f"SELECT {DB_COL_TOTAL_SCORE} AS total "
        f"FROM {DB_TABLE_COMPANY} "
        f"WHERE {DB_COL_COMPANY_CODE}=%s AND {DB_COL_REPORT_YEAR}=%s "
        f"LIMIT 1"
    )
    try:
        conn = _get_db_conn()
        try:
            row = _fetchone(conn, sql, (company_code, year))
            if not row:
                return None
            val = row.get("total")
            if val is None:
                return None
            return float(val)
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️ DB 查詢失敗（score）：{e}")
        return None

# =========================
#  LINE Callback
# =========================
@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)

    return "OK", 200

@app.route("/dashboard", methods=["GET"])
def dashboard():
    company = (request.args.get("company") or "").strip()
    return render_template("dashboard.html", company=company)


# =========================
#  Reply helpers
# =========================
def send_reply(event, text: str, quick_reply: Optional[QuickReply] = None) -> None:
    msg = TextMessage(text=text, quick_reply=quick_reply)
    line_bot_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[msg],
        )
    )

def build_main_quick_reply() -> QuickReply:
    # 鎖定成功後：年份 / Dashboard（Dashboard 先占位）
    items = [
        QuickReplyItem(action=PostbackAction(label="年份", data="ACTION=SHOW_YEARS")),
        QuickReplyItem(action=PostbackAction(label="Dashboard", data="ACTION=DASHBOARD")),
    ]
    return QuickReply(items=items)

def build_year_quick_reply(years: List[int]) -> QuickReply:
    # 只出年份，不出 dashboard
    items: List[QuickReplyItem] = []
    for y in years[:13]:
        items.append(QuickReplyItem(action=PostbackAction(label=str(y), data=f"YEAR={y}")))
    return QuickReply(items=items)

def risk_level_from_score(score: float) -> Dict[str, str]:
    """依 total_score 回傳風險等級與顏色（分數愈高→愈低風險）。"""
    # 規格鎖定：三段（高/中/低） + 紅黃綠
    if score >= 70:
        return {"level": "低風險", "emoji": "🟢"}
    if score >= 40:
        return {"level": "中風險", "emoji": "🟡"}
    return {"level": "高風險", "emoji": "🔴"}
def bar_10(score: float) -> str:
    s = max(0.0, min(100.0, score))
    filled = int(round(s / 10.0))
    filled = max(0, min(10, filled))
    return "■" * filled + "□" * (10 - filled)

# =========================
#  Message handler（鎖定公司）
# =========================
@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_id = event.source.user_id
    text = event.message.text or ""
    norm = normalize(text)

    # ===== Rich Menu：專題目的（ESG 分析）=====
    if text == "專題目的(ESG分析)":
        send_reply(
            event,
            (
                "【專題目的說明】\n\n"
                "本專題以 LINE Bot 作為互動入口，結合資料庫與視覺化儀表板，\n"
                "提供使用者快速查詢企業 ESG 相關風險資訊。\n\n"
                "透過簡化的操作流程，使用者可：\n"
                "• 鎖定特定公司\n"
                "• 查看 ESG 風險評分摘要\n"
                "• 連結至 Dashboard 取得更完整的分析結果\n\n"
                "本專題著重於「風險資訊輔助理解」，\n"
                "而非對企業進行價值或好壞判斷。"
            )
        )
        return

    # ===== Rich Menu：操作流程 =====
    if text == "操作流程":
        send_reply(
            event,
            (
                "【操作流程說明】\n\n"
                "1️⃣ 於 Rich Menu 選擇「公司查詢」\n"
                "　輸入公司代碼或公司名稱進行鎖定\n\n"
                "2️⃣ 系統回傳該公司 ESG 風險評分摘要\n"
                "　並提供 Quick Reply 操作選項\n\n"
                "3️⃣ 點選 Quick Reply 查看不同年度資料\n\n"
                "4️⃣ 選擇「查看 Dashboard」\n"
                "　即可開啟網頁版儀表板，查看詳細分析內容\n\n"
                "整體流程以快速、直覺、可 Demo 為設計核心。"
            )
        )
        return


    sess = user_sessions.get(user_id, {"state": "IDLE"})
    state = sess.get("state", "IDLE")

    # A 入口
    if is_trigger_a(norm):
        user_sessions[user_id] = {"state": "WAITING_COMPANY", **sess}
        send_reply(event, "請輸入公司代碼（4 碼）或公司名稱（例如：1102 / 亞泥）")
        return

    # 任何看起來像公司輸入，都嘗試鎖定（符合你「鎖定後可再輸入其他代碼再鎖」）
    if looks_like_company_input(norm):
        search_key = ALIAS_MAP.get(norm, norm)

        # code
        if re.fullmatch(r"\d{4}", norm):
            row = db_find_company_by_code(norm)
            if not row or not row.get("company_name"):
                send_reply(event, "查無此公司，請輸入正確的公司代碼或公司名稱。")
                return

            user_sessions[user_id] = {
                "state": "LOCKED",
                "company_code": row["company_code"],
                "company_name": row["company_name"],
            }
            send_reply(
                event,
                f"✅ 已鎖定：{row['company_code']}（{row['company_name']}）",
                quick_reply=build_main_quick_reply(),
            )
            return

        # name
        hits = db_search_companies_by_name(search_key, limit=5)
        if len(hits) == 1 and hits[0]["company_code"]:
            user_sessions[user_id] = {
                "state": "LOCKED",
                "company_code": hits[0]["company_code"],
                "company_name": hits[0]["company_name"],
            }
            send_reply(
                event,
                f"✅ 已鎖定：{hits[0]['company_code']}（{hits[0]['company_name']}）",
                quick_reply=build_main_quick_reply(),
            )
            return
        if len(hits) > 1:
            lines = ["找到多筆公司，請改輸入 4 碼代碼："]
            for i, c in enumerate(hits, start=1):
                cc = c.get("company_code", "")
                cn = c.get("company_name", "")
                if cc and cn:
                    lines.append(f"{i}. {cc}（{cn}）")
            send_reply(event, "\n".join(lines))
            return

        send_reply(event, "查無此公司，請輸入正確的公司代碼或公司名稱。")
        return

    # 其他輸入
    if state == "IDLE":
        send_reply(event, "請輸入公司代碼（4 碼）或公司名稱，或輸入 A 進入鎖定流程。")

# =========================
#  Postback handler（年份 / 分數 / Dashboard）
# =========================
@handler.add(PostbackEvent)
def handle_postback(event):
    user_id = event.source.user_id
    sess = user_sessions.get(user_id, {"state": "IDLE"})
    state = sess.get("state", "IDLE")
    data = (event.postback.data or "").strip()

    if state != "LOCKED":
        send_reply(event, "尚未鎖定公司，請先輸入公司代碼（4 碼）或公司名稱。")
        return

    company_code = str(sess.get("company_code") or "")
    company_name = str(sess.get("company_name") or "")

    if data == "ACTION=SHOW_YEARS":
        years = db_list_years(company_code)
        if not years:
            send_reply(event, f"【{company_name}】目前查不到年份資料。")
            return
        send_reply(event, "請選擇年份：", quick_reply=build_year_quick_reply(years))
        return

    if data == "ACTION=DASHBOARD":
        # ✅ Demo 版：點 Dashboard 泡泡就回傳可點擊網址（與 Rich Menu 無關）
        # TODO：把下面網址換成你們實際的測試網頁（可先固定，之後再改用 env/config）
        dashboard_base_url = (os.getenv("DASHBOARD_BASE_URL") or "https://YOUR-DASHBOARD-SITE/dashboard").strip()

        # 帶公司代碼（後續網頁可用 query 參數決定要顯示哪一家公司）
        url = f"{dashboard_base_url}?company={company_code}"

        send_reply(
            event,
            f"📊【{company_name} Dashboard】點擊下方連結查看：{url}",
        )
        return

    if data.startswith("YEAR="):
        try:
            year = int(data.split("=", 1)[1])
        except Exception:
            send_reply(event, "年份格式錯誤，請重新選擇年份。")
            return

        score = db_get_total_score(company_code, year)
        if score is None:
            send_reply(event, f"【{company_name}】{year} 年查不到分數資料。")
            return

        risk = risk_level_from_score(float(score))
        level = risk["level"]
        emoji = risk["emoji"]
        bar = bar_10(float(score))

        # 不帶 quick reply：避免多餘
        send_reply(
            event,
            f"⚖️【{company_name} ESG 風險評分】\n"
            f"年度：{year}\n"
            f"{emoji} 風險等級：{level}\n"
            f"總分：[{bar}]",
            quick_reply=build_main_quick_reply(),
        )
        return

    send_reply(event, "收到，但目前這個操作尚未支援。")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, debug=True)

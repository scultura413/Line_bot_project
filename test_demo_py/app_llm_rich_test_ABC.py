import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from dotenv import load_dotenv
from flask import Flask, request, abort, render_template
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi,
    ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# ===== alias map（放這裡）=====
ALIAS_MAP = {
    "亞泥": "亞洲水泥",
    "台積": "台積電",
    "聯發": "聯發科",
    "中鋼": "中國鋼鐵",
}

# 0) Load env
load_dotenv()

LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "").strip()

# Dashboard base url (Cloud Run / ngrok)
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")

# DB config
DB_HOST = os.getenv("DB_HOST", "127.0.0.1").strip()
DB_PORT = int((os.getenv("DB_PORT", "3306") or "3306").strip())
DB_USER = os.getenv("DB_USER", "root").strip()
DB_PASSWORD = os.getenv("DB_PASSWORD", "").strip()
DB_NAME = os.getenv("DB_NAME", "").strip()

# Table / columns (match your existing schema via .env if needed)
DB_TABLE_COMPANY = os.getenv("DB_TABLE_COMPANY", "company").strip()

# 公司代碼 / 公司名欄位（你之前資料是 company_code / company_name）
COL_CODE = os.getenv("DB_COL_COMPANY_CODE", "company_code").strip()
COL_NAME = os.getenv("DB_COL_COMPANY_NAME", "company_name").strip()

# 風險資料欄位（你之前資料是 Report_year / total_score）
COL_YEAR = os.getenv("DB_COL_REPORT_YEAR", "Report_year").strip()
COL_TOTAL = os.getenv("DB_COL_TOTAL_SCORE", "total_score").strip()

# (保留) LLM keys：目前 AB 不用，但保留 env 欄位，未來要加再用
# OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
# GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()


def require_env() -> None:
    missing = []
    if not LINE_CHANNEL_ACCESS_TOKEN:
        missing.append("LINE_CHANNEL_ACCESS_TOKEN")
    if not LINE_CHANNEL_SECRET:
        missing.append("LINE_CHANNEL_SECRET")
    if not DB_NAME:
        missing.append("DB_NAME")

    # C 功能需要 PUBLIC_BASE_URL（沒有也不會讓程式啟動失敗，只是 C 會提示設定）
    if missing:
        raise RuntimeError(
            "❌ .env 缺少必要設定：" + ", ".join(missing) + "\n"
            "請確認 app.py 同層有 .env，並已填入 LINE 與 DB 設定。"
        )


require_env()

# 1) Flask / LINE init
app = Flask(__name__)

configuration = Configuration(access_token=LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)
api_client = ApiClient(configuration)
line_bot_api = MessagingApi(api_client)

# 2) In-memory session state
# state: IDLE | WAITING_COMPANY | LOCKED
# company_id(代碼), company_name
user_sessions: Dict[str, Dict[str, Any]] = {}


def normalize(text: str) -> str:
    return (text or "").strip().replace(" ", "")


# 3) DB helpers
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


def db_find_latest_row_by_code(code4: str) -> Optional[Dict[str, Any]]:
    """
    查公司代碼，取最新一年(依 COL_YEAR DESC)那筆，回傳 company_name / report_year / total_score
    """
    sql = (
        f"SELECT {COL_CODE} AS company_code, {COL_NAME} AS company_name, "
        f"{COL_YEAR} AS report_year, {COL_TOTAL} AS total_score "
        f"FROM {DB_TABLE_COMPANY} WHERE {COL_CODE}=%s "
        f"ORDER BY {COL_YEAR} DESC LIMIT 1"
    )
    try:
        conn = _get_db_conn()
        try:
            row = _fetchone(conn, sql, (code4,))
            return row
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️ DB 查詢失敗（by code）：{e}")
        return None


def db_search_companies_by_name(name_kw: str, limit: int = 5) -> List[Dict[str, str]]:
    """
    用公司名稱 LIKE 查詢，回傳候選清單（代碼＋公司名）
    """
    sql = (
        f"SELECT {COL_CODE} AS company_code, {COL_NAME} AS company_name "
        f"FROM {DB_TABLE_COMPANY} WHERE {COL_NAME} LIKE %s "
        f"GROUP BY {COL_CODE}, {COL_NAME} "
        f"ORDER BY {COL_CODE} ASC LIMIT {int(limit)}"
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
        print(f"⚠️ DB 查詢失敗（by name）：{e}")
        return []


# 4) Risk helpers (B)
def score_to_level(score: float) -> Dict[str, str]:
    # 分數越高越好（低風險）
    if score >= 70:
        return {"level": "低風險", "emoji": "🟢"}
    if score >= 40:
        return {"level": "中風險", "emoji": "🟡"}
    return {"level": "高風險", "emoji": "🔴"}


def make_bar(score: float, width: int = 18) -> str:
    s = max(0.0, min(100.0, float(score)))
    filled = int(round((s / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


# 5) Triggers (A / B / C)
def is_trigger_a(norm: str) -> bool:
    # 依你 Rich Menu 的文字：企業ESG分析 / 開始分析
    return ("企業ESG分析" in norm) or ("開始分析" in norm) or (norm.upper() == "A")


def is_trigger_b(norm: str) -> bool:
    # 依你 Rich Menu 的文字：企業ESG風險評分
    return ("企業ESG風險評分" in norm) or ("風險評分" in norm) or ("風險分析" in norm) or (norm.upper() == "B")


def is_trigger_c(norm: str) -> bool:
    # 依你 Rich Menu 的文字：Dashboard / 風險分析 Dashboard / 詳細資料
    # 你截圖裡會出現 "Dashboard" 這個字，先抓它最穩
    return ("dashboard" in norm.lower()) or ("詳細" in norm) or (norm.upper() == "C")


def looks_like_company_input(norm: str) -> bool:
    # 4 位數代碼 or 任意中文/英文名稱關鍵字（至少 2 字元比較合理）
    if re.fullmatch(r"\d{4}", norm):
        return True
    return len(norm) >= 2


# 6) Company resolve & lock (A)
def try_lock_company(user_input: str) -> Dict[str, Any]:
    """
    回傳:
      {"ok": True, "company_code":..., "company_name":...}
      {"ok": False, "reason": "not_found"}
      {"ok": False, "reason": "multi", "candidates": [...]}
    """
    norm = normalize(user_input)
    # ===== alias resolve =====
    search_key = ALIAS_MAP.get(norm, norm)

    # code
    if re.fullmatch(r"\d{4}", norm):
        row = db_find_latest_row_by_code(norm)
        if row and row.get("company_name"):
            return {"ok": True, "company_code": norm, "company_name": str(row["company_name"])}
        return {"ok": False, "reason": "not_found"}

    # name keyword
    hits = db_search_companies_by_name(search_key, limit=5)
    if len(hits) == 1 and hits[0]["company_code"]:
        return {"ok": True, "company_code": hits[0]["company_code"], "company_name": hits[0]["company_name"]}
    if len(hits) > 1:
        return {"ok": False, "reason": "multi", "candidates": hits}
    return {"ok": False, "reason": "not_found"}


# 7) Callback endpoint
@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)

    return "OK", 200


# 7.1) Dashboard page (C) — 走同一支 Flask，GET /dashboard?company=2330
@app.route("/dashboard", methods=["GET"])
def dashboard():
    company = normalize(request.args.get("company", ""))
    if not re.fullmatch(r"\d{4}", company):
        # 不給亂打，demo 也比較穩
        return render_template(
            "dashboard.html",
            ok=False,
            error="company 參數需為 4 位數公司代碼，例如：/dashboard?company=1102",
            company_code=company,
        ), 400

    row = db_find_latest_row_by_code(company)
    if not row:
        return render_template(
            "dashboard.html",
            ok=False,
            error=f"找不到公司代碼 {company} 的資料（請確認 DB 有資料）。",
            company_code=company,
        ), 404

    name = str(row.get("company_name") or "")
    yr = row.get("report_year") or ""
    score_raw = row.get("total_score")

    score = None
    lv = None
    bar = None
    try:
        if score_raw is not None:
            score = float(score_raw)
            lv = score_to_level(score)
            bar = make_bar(score, width=18)
    except Exception:
        pass

    return render_template(
        "dashboard.html",
        ok=True,
        company_code=company,
        company_name=name,
        report_year=yr,
        score=score,
        level=lv,
        bar=bar,
    )


# 8) Reply helper
def send_reply(event, text: str) -> None:
    line_bot_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[TextMessage(text=text)],
        )
    )


def require_locked(event, sess: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if sess.get("state") != "LOCKED":
        send_reply(event, "⚠️ 你還沒鎖定公司：請先按 A（開始分析）並輸入公司代碼/名稱。")
        return None
    return sess


def build_dashboard_url(company_code: str) -> Optional[str]:
    if not PUBLIC_BASE_URL:
        return None
    qs = urlencode({"company": company_code})
    return f"{PUBLIC_BASE_URL}/dashboard?{qs}"


# 9) Message handler
@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_id = event.source.user_id
    text = event.message.text or ""
    norm = normalize(text)

    sess = user_sessions.get(user_id, {"state": "IDLE"})
    state = sess.get("state", "IDLE")

    # ---------- A trigger ----------
    if is_trigger_a(norm):
        # 已鎖定 → 提示目前鎖定，並允許直接輸入新公司更換
        if state == "LOCKED":
            user_sessions[user_id] = {"state": "WAITING_COMPANY", **sess}
            send_reply(
                event,
                f"📌 目前已鎖定：{sess.get('company_code')}（{sess.get('company_name')}）\n"
                "請輸入公司代碼（4 位數）或公司名稱來變更查詢。"
            )
            return

        # 其他狀態 → 進入等待輸入公司
        user_sessions[user_id] = {"state": "WAITING_COMPANY"}
        send_reply(
            event,
            "✅ A：鎖定公司\n"
            "請輸入公司代碼（4 位數，例如：2330）或公司名稱（例如：台積電）。"
        )
        return

    # ---------- Company input handling (WAITING_COMPANY or LOCKED) ----------
    # 需求：在 LOCKED 也可直接輸入新代碼/名稱 → 直接切換鎖定
    if state in ("WAITING_COMPANY", "LOCKED") and looks_like_company_input(norm) and (not is_trigger_b(norm)) and (not is_trigger_c(norm)):
        result = try_lock_company(norm)

        if not result.get("ok"):
            if result.get("reason") == "multi":
                candidates = result.get("candidates", [])
                lines = ["🔎 找到多筆公司，請直接輸入 4 位數公司代碼："]
                for c in candidates:
                    lines.append(f"- {c['company_code']}（{c['company_name']}）")
                send_reply(event, "\n".join(lines))
                return

            send_reply(event, "❌ 公司代碼/名稱不正確，請重新輸入。")
            return

        # lock success
        user_sessions[user_id] = {
            "state": "LOCKED",
            "company_code": result["company_code"],
            "company_name": result["company_name"],
        }
        send_reply(event, f"✅ 已鎖定：{result['company_code']}（{result['company_name']}）")
        return

    # ---------- B trigger ----------
    if is_trigger_b(norm):
        sess2 = require_locked(event, sess)
        if not sess2:
            return

        code = str(sess2.get("company_code", ""))
        name = str(sess2.get("company_name", ""))

        row = db_find_latest_row_by_code(code)
        if not row or row.get("total_score") is None:
            send_reply(event, f"⚖️【{name} ESG 風險評分】\n找不到分數資料（請確認 DB 有 {code} 的 {COL_TOTAL}）。")
            return

        try:
            score = float(row.get("total_score"))
        except Exception:
            send_reply(event, f"⚖️【{name} ESG 風險評分】\n分數格式異常：{row.get('total_score')}")
            return

        yr = row.get("report_year") or ""
        lv = score_to_level(score)
        bar = make_bar(score, width=12)

        send_reply(
            event,
            f"⚖️【{name} ESG 風險評分】\n"
            f"年度：{yr}\n"
            f"總分：{score:.2f} / 100\n"
            f"{lv['emoji']} 風險等級：{lv['level']}\n"
            f"總分：[{bar}]"
        )
        return

    # ---------- C trigger ----------
    if is_trigger_c(norm):
        sess2 = require_locked(event, sess)
        if not sess2:
            return

        code = str(sess2.get("company_code", ""))
        name = str(sess2.get("company_name", ""))

        url = build_dashboard_url(code)
        if not url:
            send_reply(
                event,
                "🧩【Dashboard】\n"
                "目前尚未設定 PUBLIC_BASE_URL，無法產生可點的外部連結。\n"
                "請在 .env 加上：\n"
                "PUBLIC_BASE_URL=https://你的ngrok或cloudrun網域"
            )
            return

        send_reply(
            event,
            "🧩【Dashboard】\n"
            f"已鎖定：{code}（{name}）\n"
            f"點我看詳細：{url}"
        )
        return

    # Default: no reply
    return


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True)

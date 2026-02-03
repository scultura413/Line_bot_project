# db_service_local.py
# 目的：給 Line Bot / Dashboard 用的「本機 MySQL 讀取層」
# 你目前 DB 結構對齊版本：
# - company.company_code  <->  company_report.company_id  (varchar(4))
# - 以 company_code/公司名稱 來查公司與報告列

import os
from typing import Any, Dict, List, Optional, Tuple

import pymysql
from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: Optional[str] = None) -> str:
    v = os.getenv(name, default)
    if v is None or v == "":
        raise ValueError(f"Missing env var: {name}")
    return v


def get_db_connection():
    """
    需要 .env：
      DB_HOST=localhost
      DB_USER=root
      DB_PASSWORD=xxxx
      DB_NAME=testdb
    """
    host = _env("DB_HOST")
    user = _env("DB_USER")
    password = _env("DB_PASSWORD")
    database = _env("DB_NAME")
    port = int(os.getenv("DB_PORT", "3306"))

    return pymysql.connect(
        host=host,
        user=user,
        password=password,
        database=database,
        port=port,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


def _normalize_company_input(user_input: str) -> str:
    return (user_input or "").strip()


def _is_company_code(s: str) -> bool:
    # 你現在 company_code 是 varchar(4)，所以四位數股票代碼最常見
    return s.isdigit() and len(s) == 4


def find_company(user_input: str) -> List[Dict[str, Any]]:
    """
    用「公司代碼(company_code)」或「公司名稱(company_name)」找公司主檔
    回傳可能多筆（名稱模糊查詢時）
    """
    q = _normalize_company_input(user_input)
    if not q:
        return []

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            if _is_company_code(q):
                sql = """
                    SELECT
                        ESG_id, company_name, industry, company_code,
                        Report_year, total_score, URL, analysis_status
                    FROM company
                    WHERE company_code = %s
                    ORDER BY Report_year DESC
                """
                cur.execute(sql, (q,))
                return list(cur.fetchall())

            # 名稱模糊查詢（避免一堆空白）
            sql = """
                SELECT
                    ESG_id, company_name, industry, company_code,
                    Report_year, total_score, URL, analysis_status
                FROM company
                WHERE company_name LIKE %s
                ORDER BY company_code ASC, Report_year DESC
                LIMIT 20
            """
            cur.execute(sql, (f"%{q}%",))
            return list(cur.fetchall())
    finally:
        conn.close()


def get_company_reports(user_input: str, report_year: Optional[int] = None) -> List[Dict[str, Any]]:
    """
    依公司代碼/名稱取回 company_report 明細（已 JOIN company）
    - user_input: '1102' 或 '台積電'
    - report_year: 若提供，會只抓該年度
    """
    q = _normalize_company_input(user_input)
    if not q:
        return []

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            params: List[Any] = []

            if _is_company_code(q):
                where_company = "c.company_code = %s"
                params.append(q)
            else:
                # 名稱查詢：如果同名/相似，先挑最像的那幾筆（但仍回傳報告明細）
                where_company = "c.company_name LIKE %s"
                params.append(f"%{q}%")

            where_year = ""
            if report_year is not None:
                where_year = " AND r.year = %s"
                params.append(int(report_year))

            sql = f"""
                SELECT
                    -- company 主檔
                    c.ESG_id AS company_ESG_id,
                    c.company_code,
                    c.company_name,
                    c.industry,
                    c.Report_year AS company_report_year,
                    c.total_score,
                    c.URL AS company_url,
                    c.analysis_status,

                    -- report 明細
                    r.id,
                    r.ESG_id,
                    r.company_id,
                    r.year,
                    r.ESG_category,
                    r.SASB_topic,
                    r.page_number,
                    r.report_claim,
                    r.greenwashing_factor,
                    r.risk_score,
                    r.external_evidence,
                    r.external_evidence_url,
                    r.consistency_status,
                    r.MSCI_flag,
                    r.adjustment_score
                FROM company_report r
                JOIN company c
                    ON r.company_id = c.company_code
                WHERE {where_company}
                {where_year}
                ORDER BY r.year DESC, r.ESG_category ASC, r.id ASC
                LIMIT 2000
            """
            cur.execute(sql, tuple(params))
            return list(cur.fetchall())
    finally:
        conn.close()


def get_company_summary(user_input: str) -> Optional[Dict[str, Any]]:
    """
    給「鎖定公司」用：回一筆最適合的公司主檔（優先最新 Report_year）
    """
    companies = find_company(user_input)
    if not companies:
        return None

    # 已在 SQL ORDER BY Report_year DESC，這裡直接取第一筆
    return companies[0]


def health_check() -> Tuple[bool, str]:
    """
    讓你快速確認：Python -> MySQL 通不通
    """
    try:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok;")
                row = cur.fetchone()
            return (row and row.get("ok") == 1, "DB connection OK")
        finally:
            conn.close()
    except Exception as e:
        return (False, f"DB connection FAILED: {e}")


if __name__ == "__main__":
    ok, msg = health_check()
    print(msg)

    # 測試：你可以改成 1102 / 2330 / 中石化 / 台積電
    test_input = "2330"
    print("\n=== get_company_summary ===")
    print(get_company_summary(test_input))

    print("\n=== get_company_reports (count) ===")
    reports = get_company_reports(test_input)
    print("rows:", len(reports))
    if reports:
        print("sample row keys:", list(reports[0].keys()))
        print("sample row:", reports[0])

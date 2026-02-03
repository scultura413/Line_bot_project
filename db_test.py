import os
from dotenv import load_dotenv
import pymysql

load_dotenv()

DB_HOST = (os.getenv("DB_HOST") or "127.0.0.1").strip()
DB_PORT = int((os.getenv("DB_PORT") or "3306").strip())
DB_USER = (os.getenv("DB_USER") or "root").strip()
DB_PASSWORD = (os.getenv("DB_PASSWORD") or "").strip()
DB_NAME = (os.getenv("DB_NAME") or "").strip()

T_COMPANY = (os.getenv("DB_TABLE_COMPANY") or "company").strip()

def main():
    if not DB_NAME:
        raise RuntimeError("❌ DB_NAME 沒設定，請先在 .env 補上 DB_NAME")

    conn = pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS cnt FROM {T_COMPANY}")
        row = cur.fetchone()
        print("✅ DB 連線成功")
        print(f"✅ {T_COMPANY} 筆數 =", row["cnt"])

    conn.close()

if __name__ == "__main__":
    main()


import configparser
import google.generativeai as genai  # 確定使用 Gemini
from flask import Flask, request, abort
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi, ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# 匯入你原本測通的資料庫工具
from db_servicer_local import get_company_reports 

app = Flask(__name__)

# --- 1. 設定與初始化 ---
config = configparser.ConfigParser()
config.read('config.ini', encoding='utf-8')

# LINE Bot 認證資訊
configuration = Configuration(access_token=config.get('line-bot', 'channel_access_token'))
handler = WebhookHandler(config.get('line-bot', 'channel_secret'))
api_client = ApiClient(configuration)
line_bot_api = MessagingApi(api_client)

# --- 修正後的 Gemini 初始化 ---
try:
    # 1. 取得 Key (確保與你的 config.ini 名字一致)
    gemini_key = config.get('gemini', 'gemini_api_key')
    genai.configure(api_key=gemini_key)
    
   # 自動尋找支援 generateContent 的模型名稱
    available_models = [m.name for m in genai.list_models() if 'generateContent' in m.supported_generation_methods]
    # 優先選擇 flash，若無則選第一個可用的
    model_name = next((m for m in available_models if 'flash' in m), available_models[0])
    
except Exception as e:
    print(f"❌ Gemini 初始化失敗: {e}")

# Session 狀態記錄：記住使用者現在查的是「那家公司」
user_sessions = {}

# --- 2. Gemini 摘要功能：自動偵測型號版 ---
def get_gemini_summary(mode, data):
    try:
        # 1. 自動列出目前帳號支援的所有模型
        available_models = [m.name for m in genai.list_models() if 'generateContent' in m.supported_generation_methods]
        
        # 2. 優先選擇 flash，因為它速度最快且對專案最友善
        model_name = 'models/gemini-1.5-flash' if 'models/gemini-1.5-flash' in available_models else available_models[0]
        active_model = genai.GenerativeModel(model_name)
        
        # 3. 設定專業稽核員角色
        role = "你是一位專業 ESG 稽核分析師，語氣堅定且具備權威感。"
        prompt = f"{role}\n請針對以下數據進行{'風險' if mode=='risk' else '亮點'}分析，給予 5-8 行肯定結論：\n{data}"
        
        # 4. 生成內容
        response = active_model.generate_content(prompt)
        print(f"📡 成功接通！正在使用模型: {model_name}")
        return response.text
        
    except Exception as e:
        return f"AI 摘要生成暫時服務中斷。原因: {str(e)}"
    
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
    user_id = event.source.user_id
    user_text = event.message.text.strip()
    
    # 按鈕 A：啟動分析流程
    if user_text in ["🔍 【企業 ESG 分析】", "🔍【企業 ESG 分析】", "開始分析"]:
        user_sessions[user_id] = "WAITING_CODE"
        send_reply(event, "🚀 已啟動分析流程！\n請輸入您想查詢的公司名稱或是股票代號")
        
        return

    # 處理公司辨識 (支援 1102 與 亞泥)
    elif user_sessions.get(user_id) == "WAITING_CODE":
        if user_text in ["1102", "亞泥", "亞洲水泥"]:
            user_sessions[user_id] = "1102"
            send_reply(event, "✅ 已成功鎖定「1102 亞泥」。\n請點擊 B、C 或 E 按鈕進行深度分析。")
        else:
            send_reply(event, "❌ 抱歉，目前僅支援「1102 亞泥」測試，請重新輸入。")

    # 按鈕 B：風險分析 (抓取 greenwashing_factor 並讓 Gemini 摘要)
    elif user_text == "⚖️ 【企業 ESG風險分析】":
        company = user_sessions.get(user_id)
        if company == "1102":
            reports = get_company_reports(company)
            # 抓取 SQL 欄位：greenwashing_factor
            summary = get_gemini_summary("risk", reports[0]['greenwashing_factor'])
            send_reply(event, f"🚨 【ESG 風險深度摘要】\n------------------\n{summary}")
        else:
            send_reply(event, "💡 請先按 A 選擇查詢的公司。")

    # 按鈕 C：最新消息 (抓取 report_claim 並讓 Gemini 摘要)
    elif "最新消息" in user_text:
        company = user_sessions.get(user_id)
        if company == "1102":
            # 確保這裡的變數名稱與 get_company_reports 回傳的一致
            reports = get_company_reports(company)
            if reports:
                # 抓取資料庫欄位
                raw_data = reports[0]['report_claim']
                # 呼叫已經測通的 Gemini 摘要函式
                summary = get_gemini_summary("news", raw_data)
                send_reply(event, f"📢 【ESG 最新動態摘要】\n------------------\n{summary}")
            else:
                send_reply(event, "❌ 資料庫中找不到亞泥的消息數據。")
            
        else:
            send_reply(event, "💡 請先按 A 選擇查詢的公司。")

    # 按鈕 E：公司資訊 (呈現 external_evidence 外部證據)
    elif user_text == "🏭 【公司資訊】":
        company = user_sessions.get(user_id)
        if company == "1102":
            reports = get_company_reports(company)
            evidence = reports[0]['external_evidence']
            url = reports[0]['external_evidence_url']
            reply = f"🏢 亞泥 (1102) 外部查核資訊：\n\n{evidence}\n\n🔗 來源：{url}"
            send_reply(event, reply)
        else:
            send_reply(event, "💡 請先按 A 選擇查詢的公司。")

    # 按鈕 F：使用說明
    elif user_text == "📘 【使用說明】":
        send_reply(event, "🌟 ESG-LAB：利用 Google Gemini 技術，為您精煉最真實的企業永續數據。")

    else:
        # 這裡就是解決昨天「暗號」問題的處理，非選單指令就不隨便回覆
        pass

def send_reply(event, text):
    line_bot_api.reply_message(
        ReplyMessageRequest(
            reply_token=event.reply_token,
            messages=[TextMessage(text=text)]
        )
    )

if __name__ == "__main__":
    # port 改回你習慣的 5001 或 5000
    app.run(host="0.0.0.0", port=5001, debug=True)

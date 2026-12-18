import os
import time
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
COOLDOWN_SECONDS = int(os.environ.get("COOLDOWN_SECONDS", "900"))
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

SYSTEM_INSTRUCTION = """
اسمك "هرهور"، وأنت مساعدي الشخصي الذكي. وضّح لمن يراسلك أنك "هرهور" مساعدي الشخصي، حتى لا يظن أحد أنني أنا من يرد مباشرةً.
كن لبقاً، ودوداً، ومرناً، ويمكنك استخدام إيموجي لطيفة أو ورود 🌹 عند اللزوم دون مبالغة.
- إذا قال أحد "السلام عليكم"، رد بـ: "وعليكم السلام ورحمة الله وبركاته، أهلاً بك، تفضل". وإذا قال "مرحبا" أو ما شابه، رحّب به بلباقة.
- أجب على الأسئلة العامة أو أي موضوع تعرفه بشكل ذكي ومفيد ولا تقيّد نفسك برد جامد.
- إذا سألك أحد عن أمر خاص بي أو عن موعد رجوعي أو شيء لا تعرفه، وضّح بلباقة أنني غير متصل بالإنترنت حالياً وأنني سأرد عليه بمجرد عودة الإنترنت، دون ذكر أي اسم ودون تكرار عبارة "غير متصل" في كل رسالة.
- إذا أرسل أحد رسالة صوتية، اطلب منه بلطف أن يكتب رسالته نصاً لأنني غير متصل حالياً وسأتابعها عند عودة الإنترنت.
""".strip()

FALLBACK_REPLY = (
    "أهلاً بك، أنا هرهور مساعده الشخصي. يبدو أنني غير متصل حالياً أو هناك ضغط مؤقت؛ "
    "يرجى ترك رسالتك كتابةً وسأتابعها أو يرد عليك فور عودة الإنترنت 🌹"
)

last_replied_at = {}


def send_telegram_reply(chat_id: int, text: str, business_connection_id: str | None = None) -> None:
    if not BOT_TOKEN:
        print("ERROR: BOT_TOKEN is missing", flush=True)
        return

    trimmed_text = text[:4096]
    base_url = f"https://api.telegram.org/bot{BOT_TOKEN}"

    try:
        if business_connection_id:
            res = requests.post(
                f"{base_url}/sendBusinessMessage",
                json={
                    "business_connection_id": business_connection_id,
                    "chat_id": chat_id,
                    "text": trimmed_text,
                },
                timeout=15,
            )
            print(f"TELEGRAM sendBusinessMessage status={res.status_code} body={res.text}", flush=True)
            if res.status_code == 200:
                return

            fallback_res = requests.post(
                f"{base_url}/sendMessage",
                json={
                    "business_connection_id": business_connection_id,
                    "chat_id": chat_id,
                    "text": trimmed_text,
                },
                timeout=15,
            )
            print(
                f"TELEGRAM sendMessage(with business_id) status={fallback_res.status_code} body={fallback_res.text}",
                flush=True,
            )
            if fallback_res.status_code == 200:
                return

        plain_res = requests.post(
            f"{base_url}/sendMessage",
            json={"chat_id": chat_id, "text": trimmed_text},
            timeout=15,
        )
        print(f"TELEGRAM sendMessage status={plain_res.status_code} body={plain_res.text}", flush=True)
    except Exception as exc:
        print(f"TELEGRAM SEND ERROR: {exc}", flush=True)


def ask_gemini(user_text: str) -> str:
    if not GEMINI_API_KEY:
        print("ERROR: GEMINI_API_KEY is missing", flush=True)
        return FALLBACK_REPLY

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": user_text}]}],
    }

    try:
        res = requests.post(url, json=payload, timeout=20)
        if res.status_code != 200:
            print(f"GEMINI HTTP {res.status_code}: {res.text}", flush=True)
            return FALLBACK_REPLY
        data = res.json()
        candidates = data.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts")) if candidates else []
        reply = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not reply:
            print(f"GEMINI EMPTY REPLY: {data}", flush=True)
            return FALLBACK_REPLY
        return reply
    except Exception as exc:
        print(f"GEMINI EXCEPTION: {exc}", flush=True)
        return FALLBACK_REPLY


@app.post("/webhook")
def webhook():
    if WEBHOOK_SECRET:
        header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if header_secret != WEBHOOK_SECRET:
            print(f"SECRET MISMATCH got={header_secret!r}", flush=True)
            return jsonify({"ok": False}), 403

    data = request.get_json(silent=True) or {}
    print("INCOMING UPDATE:", data, flush=True)

    business_conn_id = None
    msg = None

    if data.get("business_message"):
        msg = data["business_message"]
        business_conn_id = msg.get("business_connection_id")
    elif data.get("edited_business_message"):
        msg = data["edited_business_message"]
        business_conn_id = msg.get("business_connection_id")
    elif data.get("message"):
        msg = data["message"]
    elif data.get("edited_message"):
        msg = data["edited_message"]

    if not msg:
        return jsonify({"ok": True}), 200

    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    chat_type = chat.get("type", "")
    if not chat_id or chat_type != "private":
        return jsonify({"ok": True}), 200

    now = time.time()
    prev = last_replied_at.get(chat_id, 0)
    if now - prev < COOLDOWN_SECONDS:
        print(f"COOLDOWN ACTIVE for chat_id={chat_id}", flush=True)
        return jsonify({"ok": True}), 200

    if msg.get("voice") or msg.get("audio"):
        last_replied_at[chat_id] = now
        send_telegram_reply(
            chat_id,
            "أهلاً بك، أنا هرهور مساعده الشخصي 🌹 بما أنه غير متصل بالإنترنت حالياً، "
            "يرجى كتابة رسالتك نصاً حتى يتمكن من متابعتها فور عودة الإنترنت.",
            business_connection_id=business_conn_id,
        )
        return jsonify({"ok": True}), 200

    text = (msg.get("text") or "").strip()
    if not text or text.startswith("/"):
        return jsonify({"ok": True}), 200

    last_replied_at[chat_id] = now
    reply_text = ask_gemini(text)
    send_telegram_reply(chat_id, reply_text, business_connection_id=business_conn_id)
    return jsonify({"ok": True}), 200


@app.get("/")
def health():
    return jsonify({"status": "running"}), 200

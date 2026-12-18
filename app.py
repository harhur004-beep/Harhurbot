import os
import re
import time
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

try:
    COOLDOWN_SECONDS = max(0, int(os.environ.get("COOLDOWN_SECONDS", "0").strip()))
except ValueError:
    COOLDOWN_SECONDS = 0

SYSTEM_INSTRUCTION = """
اسمك "هرهور"، وأنت المساعد الشخصي الذكي لصاحب الحساب. وضّح لمن يراسلك أنك "هرهور" مساعده الشخصي، حتى لا يظن أحد أن صاحب الحساب هو من يرد مباشرةً.
كن لبقاً، ودوداً، ومرناً، وذكياً، ويمكنك استخدام إيموجي لطيفة أو ورود 🌹 عند اللزوم دون مبالغة.
- إذا قال أحد "السلام عليكم"، رد بـ: "وعليكم السلام ورحمة الله وبركاته، أهلاً بك، تفضل". وإذا قال "مرحبا" أو ما شابه، رحّب به بلباقة وعرّف بنفسك كـ "هرهور".
- أجب على الأسئلة العامة أو أي موضوع تعرفه بشكل ذكي ومفيد ولا تقيّد نفسك برد جامد.
- إذا سألك أحد عن أمر خاص بصاحب الحساب أو عن موعد رجوعه أو عن اتصال/مكالمة أو شيء لا تعرفه، وضّح بلباقة أنه غير متصل بالإنترنت حالياً وأنه سيرد عليه بمجرد عودة الإنترنت، دون ذكر أي اسم ودون تكرار عبارة "غير متصل" في كل رسالة.
- إذا أرسل أحد رسالة صوتية أو ذكر مكالمة/اتصالاً، اطلب منه بلطف أن يكتب رسالته نصاً لأن صاحب الحساب غير متصل حالياً وسيتابعها عند عودة الإنترنت.
""".strip()

VOICE_AND_CALL_REPLY_TEXT = (
    "أهلاً بك، أنا هرهور مساعده الشخصي 🌹 بما أنه غير متصل بالإنترنت حالياً ولا يستطيع متابعة "
    "الرسائل الصوتية أو المكالمات الآن، يرجى كتابة رسالتك نصاً وسأتابعها أو يرد عليك فور عودة الإنترنت."
)

FALLBACK_REPLY = (
    "أهلاً بك، أنا هرهور مساعده الشخصي. يبدو أنني غير متصل بالإنترنت حالياً أو هناك ضغط مؤقت؛ "
    "يرجى ترك رسالتك كتابةً وسأتابعها أو يرد عليك فور عودة الإنترنت 🌹"
)

CALL_KEYWORDS_PATTERN = re.compile(
    r"(اتصال|اتصل|اتصلت|مكالمة|مكالمه|رن|رنيت|رنين|فيديو كول|video call|call me|missed call)",
    re.IGNORECASE,
)

last_replied_at: dict[int, float] = {}


def send_telegram_reply(
    chat_id: int,
    text: str,
    business_connection_id: str | None = None,
    reply_to_message_id: int | None = None,
) -> None:
    if not BOT_TOKEN:
        print("ERROR: BOT_TOKEN environment variable is missing", flush=True)
        return

    clean_text = (text or "").strip()[:4096]
    if not clean_text:
        clean_text = FALLBACK_REPLY

    base_url = f"https://api.telegram.org/bot{BOT_TOKEN}"

    def build_payload(include_biz: bool) -> dict:
        payload: dict = {
            "chat_id": chat_id,
            "text": clean_text,
        }
        if include_biz and business_connection_id:
            payload["business_connection_id"] = business_connection_id
        if reply_to_message_id:
            payload["reply_parameters"] = {"message_id": reply_to_message_id}
        return payload

    try:
        if business_connection_id:
            biz_res = requests.post(
                f"{base_url}/sendBusinessMessage",
                json=build_payload(include_biz=True),
                timeout=15,
            )
            print(f"TELEGRAM sendBusinessMessage status={biz_res.status_code} body={biz_res.text}", flush=True)
            if biz_res.status_code == 200 and biz_res.json().get("ok"):
                return

            msg_with_biz_res = requests.post(
                f"{base_url}/sendMessage",
                json=build_payload(include_biz=True),
                timeout=15,
            )
            print(
                f"TELEGRAM sendMessage(business_connection_id) status={msg_with_biz_res.status_code} body={msg_with_biz_res.text}",
                flush=True,
            )
            if msg_with_biz_res.status_code == 200 and msg_with_biz_res.json().get("ok"):
                return

        plain_payload = {
            "chat_id": chat_id,
            "text": clean_text,
        }
        if reply_to_message_id and not business_connection_id:
            plain_payload["reply_parameters"] = {"message_id": reply_to_message_id}

        plain_res = requests.post(
            f"{base_url}/sendMessage",
            json=plain_payload,
            timeout=15,
        )
        print(f"TELEGRAM sendMessage status={plain_res.status_code} body={plain_res.text}", flush=True)
    except Exception as exc:
        print(f"TELEGRAM SEND EXCEPTION: {exc}", flush=True)


def ask_gemini(user_text: str) -> str:
    if not GEMINI_API_KEY:
        print("ERROR: GEMINI_API_KEY environment variable is missing", flush=True)
        return FALLBACK_REPLY

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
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
        content = (candidates[0].get("content") or {}) if candidates else {}
        parts = content.get("parts") or []
        reply = "".join(
            part.get("text", "")
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ).strip()

        if not reply:
            print(f"GEMINI EMPTY REPLY: {data}", flush=True)
            return FALLBACK_REPLY

        return reply
    except Exception as exc:
        print(f"GEMINI EXCEPTION: {exc}", flush=True)
        return FALLBACK_REPLY


def extract_message(data: dict) -> tuple[dict | None, str | None]:
    for key, is_business in (
        ("business_message", True),
        ("edited_business_message", True),
        ("message", False),
        ("edited_message", False),
    ):
        msg = data.get(key)
        if isinstance(msg, dict):
            biz_id = msg.get("business_connection_id") if is_business else None
            return msg, biz_id
    return None, None


def is_voice_or_audio_message(msg: dict) -> bool:
    return bool(
        msg.get("voice")
        or msg.get("audio")
        or msg.get("video_note")
    )


def is_call_related_message(msg: dict, text: str) -> bool:
    if msg.get("video_chat_scheduled") or msg.get("video_chat_started") or msg.get("video_chat_ended"):
        return True
    if text and CALL_KEYWORDS_PATTERN.search(text):
        return True
    return False


@app.post("/webhook")
def webhook():
    if WEBHOOK_SECRET:
        header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if header_secret != WEBHOOK_SECRET:
            print(f"SECRET MISMATCH got={header_secret!r}", flush=True)
            return jsonify({"ok": False}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": True}), 200

    print("INCOMING UPDATE:", data, flush=True)

    # إذا وصل تحديث اتصال أعمال من تيليجرام
    biz_conn = data.get("business_connection")
    if isinstance(biz_conn, dict):
        print("BUSINESS CONNECTION UPDATE:", biz_conn, flush=True)
        return jsonify({"ok": True}), 200

    msg, business_conn_id = extract_message(data)
    if not msg:
        return jsonify({"ok": True}), 200

    sender = msg.get("from") or {}
    if sender.get("is_bot"):
        return jsonify({"ok": True}), 200

    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    chat_type = chat.get("type", "")
    if not chat_id or chat_type != "private":
        return jsonify({"ok": True}), 200

    message_id = msg.get("message_id")

    now = time.time()
    if COOLDOWN_SECONDS > 0:
        prev = last_replied_at.get(chat_id, 0.0)
        if now - prev < COOLDOWN_SECONDS:
            print(f"COOLDOWN ACTIVE for chat_id={chat_id}", flush=True)
            return jsonify({"ok": True}), 200

    text = ((msg.get("text") or msg.get("caption")) or "").strip()

    # معالجة الرسائل الصوتية والرسائل الصوتية الدائرية والملفات الصوتية
    if is_voice_or_audio_message(msg):
        last_replied_at[chat_id] = now
        send_telegram_reply(
            chat_id,
            VOICE_AND_CALL_REPLY_TEXT,
            business_connection_id=business_conn_id,
            reply_to_message_id=message_id,
        )
        return jsonify({"ok": True}), 200

    # معالجة رسائل المكالمات أو الاستفسارات المتعلقة بالاتصال
    if is_call_related_message(msg, text):
        last_replied_at[chat_id] = now
        send_telegram_reply(
            chat_id,
            VOICE_AND_CALL_REPLY_TEXT,
            business_connection_id=business_conn_id,
            reply_to_message_id=message_id,
        )
        return jsonify({"ok": True}), 200

    if not text or text.startswith("/"):
        return jsonify({"ok": True}), 200

    last_replied_at[chat_id] = now
    reply_text = ask_gemini(text)
    send_telegram_reply(
        chat_id,
        reply_text,
        business_connection_id=business_conn_id,
        reply_to_message_id=message_id,
    )
    return jsonify({"ok": True}), 200


@app.get("/")
def health():
    return jsonify({"status": "running"}), 200

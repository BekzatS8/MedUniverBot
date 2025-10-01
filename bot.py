# bot.py  -- python-telegram-bot 13.15 (synchronous)
import json
import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path
import re
import html
from time import sleep

from dotenv import load_dotenv
load_dotenv()

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    Update,
)
from telegram.ext import (
    Updater,
    CommandHandler,
    CallbackQueryHandler,
    CallbackContext,
    MessageHandler,
    Filters,
)
from telegram.utils.request import Request
from telegram.error import NetworkError, TimedOut

# === CONFIG ===
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID = os.environ.get("ADMIN_ID", "").strip()  # optional

if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN is not set. Put it into a .env next to bot.py or set an environment variable.")

# === LOGGING ===
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# === PATHS ===
BASE_DIR = Path(__file__).parent
LOCALES_DIR = BASE_DIR / "locales"
DOCS_DIR = BASE_DIR / "docs"   # expects docs/ru/ and docs/kz/
DB_DIR = BASE_DIR / "db"
DB_PATH = DB_DIR / "onboarding_bot.db"
RECEIPTS_DIR = BASE_DIR / "receipts"
MEDIA_DIR = BASE_DIR / "media"  # about.jpg, about.mp4 go here

DB_DIR.mkdir(parents=True, exist_ok=True)
RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
DOCS_DIR.mkdir(parents=True, exist_ok=True)
MEDIA_DIR.mkdir(parents=True, exist_ok=True)
LOCALES_DIR.mkdir(parents=True, exist_ok=True)

# === DB ===
conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
cursor = conn.cursor()
cursor.execute("""
CREATE TABLE IF NOT EXISTS users (
    chat_id INTEGER PRIMARY KEY,
    lang TEXT,
    confirmed_docs INTEGER DEFAULT 0,
    timestamp_confirm TEXT
)
""")
conn.commit()

# ensure columns for file flow and intro confirmation (add if missing)
def ensure_columns():
    cursor.execute("PRAGMA table_info(users)")
    cols = [r[1] for r in cursor.fetchall()]
    if "file_index" not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN file_index INTEGER DEFAULT -1")
    if "file_lang" not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN file_lang TEXT DEFAULT 'ru'")
    if "intro_confirmed" not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN intro_confirmed INTEGER DEFAULT 0")
    if "timestamp_intro" not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN timestamp_intro TEXT")
    conn.commit()

ensure_columns()

# === LOCALES ===
TEXTS = {}
def load_locale_file(lang_dir: Path):
    if not lang_dir.exists():
        return {}
    primary = lang_dir / "messages.json"
    if primary.exists():
        try:
            return json.loads(primary.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("Failed to load %s", primary)
            return {}
    # fallback any json
    for p in lang_dir.glob("*.json"):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}

for lang in ("ru", "kz"):
    TEXTS[lang] = load_locale_file(LOCALES_DIR / lang)

def get_text(lang: str, key: str) -> str:
    # prefer exact lang, fallback to ru
    return TEXTS.get(lang, {}).get(key) or TEXTS.get("ru", {}).get(key) or ""

# === Helpers for filenames & descriptions ===
def safe_key_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    return re.sub(r'[^0-9a-zA-Z]+', '_', stem).lower()

def _leading_number_from_name(name: str):
    m = re.match(r'^\s*0*([0-9]+)', name)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None

def get_sorted_files_for_lang(lang: str):
    folder = DOCS_DIR / lang
    if not folder.exists():
        return []
    allowed = {".pdf", ".docx", ".doc", ".txt"}
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in allowed]

    # фильтр: исключаем 06_documents.* из списка
    files = [p for p in files if safe_key_from_filename(p.name) != "06_documents"]

    def sort_key(p: Path):
        num = _leading_number_from_name(p.name)
        return (num if num is not None else 9999, p.name.lower())

    return sorted(files, key=sort_key)


def get_file_description(lang: str, index: int, filename: str) -> str:
    stem_key = f"{safe_key_from_filename(filename)}_desc"
    v = get_text(lang, stem_key)
    if v:
        return v
    index_key = f"file_{index+1}_desc"
    v = get_text(lang, index_key)
    if v:
        return v
    v = get_text(lang, "file_default_desc")
    if v:
        return v
    return ""

# find intro document by strict safe-key "06_documents"
def find_intro_doc(lang: str):
    target_key = "06_documents"
    # search docs/lang
    lang_folder = DOCS_DIR / lang
    candidates = []
    allowed = {".pdf", ".docx", ".doc", ".txt"}
    if lang_folder.exists():
        for p in lang_folder.iterdir():
            if p.is_file() and p.suffix.lower() in allowed:
                if safe_key_from_filename(p.name) == target_key:
                    candidates.append(p)
    # also search root and media
    for folder in (BASE_DIR, MEDIA_DIR):
        if folder.exists():
            for p in folder.iterdir():
                if p.is_file() and p.suffix.lower() in allowed:
                    if safe_key_from_filename(p.name) == target_key:
                        candidates.append(p)
    return candidates[0] if candidates else None

# === Keyboards ===
def lang_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Русский", callback_data="setlang|ru"),
         InlineKeyboardButton("Қазақша", callback_data="setlang|kz")]
    ])

def main_reply_kb(lang: str, chat_id: int):
    cursor.execute("SELECT confirmed_docs FROM users WHERE chat_id=?", (chat_id,))
    row = cursor.fetchone()
    confirmed = bool(row and row[0] == 1)
    t = "ru" if lang == "ru" else "kz"

    # labels (use locales where available)
    about = get_text(t, "about_title") or ("О компании" if t=="ru" else "Компания туралы")
    docs = get_text(t, "docs_title") or ("Документы" if t=="ru" else "Құжаттар")
    where = get_text(t, "where_title") or ("Куда сдавать" if t=="ru" else "Қайда тапсыру")
    files = get_text(t, "files_title") or ("Файлы" if t=="ru" else "Файлдар")
    notify_label = get_text(t, "notify_title") or ("Уведомления" if t == "ru" else "Хабарлау")
    docs6_label = get_text(t, "docs6_title") or ("Докс 6" if t=="ru" else "Докс 6")

    # 2 columns x 3 rows: [[a, b], [c, d], [e, f]]
    kb = [
        [KeyboardButton(about), KeyboardButton(docs)],
        [KeyboardButton(where), KeyboardButton(files)],
        [KeyboardButton(notify_label), KeyboardButton(docs6_label)]
    ]
    return ReplyKeyboardMarkup(kb, resize_keyboard=True, one_time_keyboard=False)

def file_flow_kb(lang: str, index: int):
    t = "ru" if lang == "ru" else "kz"
    ok = get_text(t, "confirm_button") or ("Ознакомился" if lang == "ru" else "Таныстымын")
    cancel = get_text(t, "cancel") or ("Отмена" if lang == "ru" else "Болдырмау")
    return InlineKeyboardMarkup([[InlineKeyboardButton(ok, callback_data=f"file_confirm|{t}|{index}"),
                                  InlineKeyboardButton(cancel, callback_data=f"file_cancel|{t}|{index}")]])

# intro confirmation keyboard (for docs6 / 06_documents)
def intro_flow_kb(lang: str):
    t = "ru" if lang == "ru" else "kz"
    ok = get_text(t, "confirm_button") or ("Ознакомился" if t=="ru" else "Таныстымын")
    cancel = get_text(t, "cancel") or ("Отмена" if t=="ru" else "Болдырмау")
    return InlineKeyboardMarkup([[InlineKeyboardButton(ok, callback_data=f"intro_confirm|{t}"),
                                  InlineKeyboardButton(cancel, callback_data=f"intro_cancel|{t}")]])

# === DB helpers for file flow ===
def set_file_progress(chat_id: int, index: int, lang: str):
    cursor.execute("INSERT OR IGNORE INTO users(chat_id, lang, confirmed_docs, file_index, file_lang) VALUES(?,?,?,?,?)",
                   (chat_id, lang, 0, -1, 'ru'))
    cursor.execute("UPDATE users SET file_index=?, file_lang=? WHERE chat_id=?", (index, lang, chat_id))
    conn.commit()

def get_file_progress(chat_id: int):
    cursor.execute("SELECT file_index, file_lang FROM users WHERE chat_id=?", (chat_id,))
    row = cursor.fetchone()
    if not row:
        return -1, 'ru'
    return (row[0] if row[0] is not None else -1, row[1] or 'ru')

# === Safe send helper (retries) ===
def safe_send(bot, *args, retries=3, backoff=1, **kwargs):
    last_exc = None
    for attempt in range(1, retries+1):
        try:
            return bot.send_message(*args, **kwargs)
        except (NetworkError, TimedOut) as e:
            last_exc = e
            logger.warning("send_message failed (attempt %s/%s): %s", attempt, retries, e)
            sleep(backoff * attempt)
        except Exception as e:
            logger.exception("Unexpected error while sending message: %s", e)
            raise
    logger.error("All send_message attempts failed: %s", last_exc)
    raise last_exc

# === Main flows ===
def start(update: Update, context: CallbackContext):
    chat_id = update.effective_chat.id
    cursor.execute("INSERT OR IGNORE INTO users(chat_id, lang, confirmed_docs) VALUES(?,?,0)", (chat_id, "ru"))
    conn.commit()
    # build greeting: try to use greeting_both; if absent, fallback to ru+ kz greeting keys
    greeting_both = get_text("ru", "greeting_both")
    if not greeting_both:
        greeting_both = f"{get_text('ru','greeting') or 'Здравствуйте! Я помогу вам со сбором и ознакомлением документов.'}\n\n" \
                        f"{get_text('kz','greeting') or 'Сәлем! Мен сізге құжаттарды жинауға және танысуға көмектесемін.'}"
    choose_both = get_text("ru", "choose_both") or f"{get_text('ru','choose_lang')} / {get_text('kz','choose_lang')}"
    try:
        safe_send(context.bot, chat_id=chat_id, text=greeting_both)
        safe_send(context.bot, chat_id=chat_id, text=choose_both, reply_markup=lang_keyboard())
    except Exception as e:
        logger.exception("Failed to send start messages: %s", e)

def send_file_at_index(chat_id: int, lang: str, index: int, context: CallbackContext):
    files = get_sorted_files_for_lang(lang)
    if index < 0 or index >= len(files):
        set_file_progress(chat_id, -1, lang)
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "files_completed") or get_text(lang, "main_menu"), reply_markup=main_reply_kb(lang, chat_id))
        return
    p = files[index]
    desc = get_file_description(lang, index, p.name)
    if desc:
        context.bot.send_message(chat_id=chat_id, text=desc, reply_markup=ReplyKeyboardRemove())
    else:
        context.bot.send_message(chat_id=chat_id, text=f"{p.name}", reply_markup=ReplyKeyboardRemove())
    try:
        with open(p, "rb") as f:
            context.bot.send_document(chat_id=chat_id, document=f, filename=p.name)
    except Exception:
        logger.exception("Failed to send file %s", p)
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "file_send_error") or "Не удалось отправить файл.", reply_markup=main_reply_kb(lang, chat_id))
        set_file_progress(chat_id, -1, lang)
        return
    context.bot.send_message(chat_id=chat_id, text=get_text(lang, "confirm_prompt") or "Подтвердите ознакомление:", reply_markup=file_flow_kb(lang, index))
    set_file_progress(chat_id, index, lang)

def callback_handler(update: Update, context: CallbackContext):
    query = update.callback_query
    query.answer()
    data = (query.data or "")
    parts = data.split("|")
    action = parts[0] if parts else ""
    lang = parts[1] if len(parts) > 1 else "ru"
    chat_id = query.from_user.id

    if action == "setlang":
        cursor.execute("INSERT OR IGNORE INTO users(chat_id, lang, confirmed_docs) VALUES(?,?,0)", (chat_id, lang))
        cursor.execute("UPDATE users SET lang=? WHERE chat_id=?", (lang, chat_id))
        conn.commit()
        try:
            query.message.delete()
        except Exception:
            pass
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "main_menu") or "", reply_markup=main_reply_kb(lang, chat_id))
        return

    if action == "file_confirm":
        if len(parts) < 3:
            query.message.reply_text("Bad callback data.")
            return
        try:
            idx = int(parts[2])
        except Exception:
            idx, _ = get_file_progress(chat_id)
        files = get_sorted_files_for_lang(lang)
        next_idx = idx + 1
        if next_idx < len(files):
            send_file_at_index(chat_id, lang, next_idx, context)
            return
        else:
            set_file_progress(chat_id, -1, lang)
            context.bot.send_message(chat_id=chat_id, text=get_text(lang, "files_completed") or "Все файлы просмотрены.", reply_markup=main_reply_kb(lang, chat_id))
            return

    if action == "file_cancel":
        set_file_progress(chat_id, -1, lang)
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "file_flow_cancelled") or get_text(lang, "main_menu"), reply_markup=main_reply_kb(lang, chat_id))
        return

    if action == "confirm":
        cursor.execute("SELECT confirmed_docs FROM users WHERE chat_id=?", (chat_id,))
        row = cursor.fetchone()
        if row and row[0] == 1:
            context.bot.send_message(chat_id=chat_id, text=get_text(lang, "already_confirmed"), reply_markup=main_reply_kb(lang, chat_id))
            return
        ts = datetime.utcnow().isoformat()
        cursor.execute("UPDATE users SET confirmed_docs=1, timestamp_confirm=? WHERE chat_id=?", (ts, chat_id))
        conn.commit()
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "confirmed") or "Спасибо — отметка сохранена.")
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "main_menu") or "", reply_markup=main_reply_kb(lang, chat_id))
        return

    if action == "intro_confirm":
        # mark intro as confirmed
        cursor.execute("SELECT intro_confirmed FROM users WHERE chat_id=?", (chat_id,))
        row = cursor.fetchone()
        if row and row[0] == 1:
            context.bot.send_message(chat_id=chat_id, text=get_text(lang, "already_confirmed") or ("Вы уже подтвердили ознакомление." if lang=="ru" else "Сіз бұрыннан танысқаныңызды растадыңыз."), reply_markup=main_reply_kb(lang, chat_id))
            return
        ts = datetime.utcnow().isoformat()
        cursor.execute("UPDATE users SET intro_confirmed=1, timestamp_intro=? WHERE chat_id=?", (ts, chat_id))
        conn.commit()
        msg = get_text(lang, "intro_confirmed") or ("Спасибо — вводный инструктаж зафиксирован." if lang=="ru" else "Рақмет — кіріспе нұсқаулық тіркелді.")
        context.bot.send_message(chat_id=chat_id, text=msg, reply_markup=main_reply_kb(lang, chat_id))
        return

    if action == "intro_cancel":
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "file_flow_cancelled") or ( "Отмена" if lang=="ru" else "Болдырмау"), reply_markup=main_reply_kb(lang, chat_id))
        return

    context.bot.send_message(chat_id=chat_id, text="OK")

# === notify builder ===
def build_notify_messages(lang: str):
    data = TEXTS.get(lang, {}) or TEXTS.get("ru", {}) or {}
    parts = []

    header = data.get("notify_header") or data.get("notify_title")
    if header:
        parts.append(f"<b>{html.escape(header)}</b>")

    intro = data.get("notify_intro")
    if intro:
        parts.append(html.escape(intro))

    events = data.get("events", [])
    if events:
        ev_lines = "\n".join(f"• {html.escape(e)}" for e in events)
        parts.append(ev_lines)

    why_title = data.get("why_title")
    if why_title:
        parts.append(f"<b>{html.escape(why_title)}</b>")
    why_text = data.get("why_text")
    if why_text:
        parts.append(html.escape(why_text))

    when_title = data.get("when_title")
    if when_title:
        parts.append(f"<b>{html.escape(when_title)}</b>")
    when_text = data.get("when_text")
    if when_text:
        parts.append(html.escape(when_text))

    doc_title = data.get("documents_title")
    if doc_title:
        parts.append(f"<b>{html.escape(doc_title)}</b>")
    doc_table = data.get("documents_table", [])
    if doc_table:
        table_lines = []
        for row in doc_table:
            event = row.get("event", "")
            docs = row.get("docs", row.get("required_documents", ""))
            table_lines.append(f"• <b>{html.escape(event)}</b> — {html.escape(docs)}")
        parts.append("\n".join(table_lines))

    contacts_note = data.get("contacts_note")
    contacts_phone = data.get("contacts_phone")
    contacts_email = data.get("contacts_email")
    contact_lines = []
    if contacts_note:
        contact_lines.append(html.escape(contacts_note))
    if contacts_phone:
        contact_lines.append(f"📞 {html.escape(contacts_phone)}")
    if contacts_email:
        contact_lines.append(f"✉️ {html.escape(contacts_email)}")
    if contact_lines:
        parts.append("\n".join(contact_lines))

    footer = data.get("footer")
    if footer:
        parts.append(html.escape(footer))

    return parts

def text_handler(update: Update, context: CallbackContext):
    chat_id = update.effective_chat.id
    text = (update.message.text or "").strip()
    cursor.execute("SELECT lang FROM users WHERE chat_id=?", (chat_id,))
    row = cursor.fetchone()
    lang = row[0] if row and row[0] else "ru"

    # === О компании ===
    if text == get_text(lang, "about_title"):
        about_text = get_text(lang, "about_text") or "Информация о компании пока не добавлена."
        context.bot.send_message(
            chat_id=chat_id,
            text=about_text,
            reply_markup=main_reply_kb(lang, chat_id)
        )

        media_dir = MEDIA_DIR
        if media_dir.exists():
            img_path = media_dir / "about.jpg"
            if img_path.exists():
                try:
                    with open(img_path, "rb") as f:
                        context.bot.send_photo(chat_id=chat_id, photo=f)
                except Exception:
                    logger.exception("Failed to send about.jpg")
            video_path = media_dir / "about.mp4"
            if video_path.exists():
                try:
                    with open(video_path, "rb") as vf:
                        context.bot.send_video(chat_id=chat_id, video=vf)
                except (NetworkError, TimedOut, Exception) as e:
                    logger.exception("Failed to send video as video, trying as document: %s", e)
                    try:
                        with open(video_path, "rb") as vf2:
                            context.bot.send_document(chat_id=chat_id, document=vf2, filename=video_path.name)
                        msg = get_text(lang, "video_sent_as_document") or ("Видео отправлено как файл." if lang=="ru" else "Бейне файл ретінде жіберілді.")
                        context.bot.send_message(chat_id=chat_id, text=msg)
                    except Exception:
                        logger.exception("Failed to send video as document too.")
        return

    # === Перечень документов ===
    if text == get_text(lang, "docs_title"):
        docs_list = get_text(lang, "docs_list") or get_text(lang, "docs_text")
        context.bot.send_message(chat_id=chat_id, text=docs_list, reply_markup=ReplyKeyboardRemove())
        context.bot.send_message(
            chat_id=chat_id,
            text=get_text(lang, "confirm_prompt") or "",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(get_text(lang,"confirm_button") or ("Ознакомился" if lang=="ru" else "Таныстымын"), callback_data=f"confirm|{lang}")]])
        )
        return

    # === Где подавать документы ===
    if text == get_text(lang, "where_title"):
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "where_text"), reply_markup=main_reply_kb(lang, chat_id))
        return

    # === Уведомления в отдел кадров (локализованная кнопка) ===
    if text == get_text(lang, "notify_title"):
        messages = build_notify_messages(lang)
        if not messages:
            fallback = get_text(lang, "notify_hr") or get_text(lang, "notify_hr_short") or ""
            context.bot.send_message(chat_id=chat_id, text=fallback or ("(Информация отсутствует.)"))
            context.bot.send_message(chat_id=chat_id, text=get_text(lang, "main_menu") or "", reply_markup=main_reply_kb(lang, chat_id))
            return

        # Объединяем все части в одно аккуратное HTML-сообщение с жирными заголовками
        full_msg = "\n\n".join(messages)

        try:
            context.bot.send_message(chat_id=chat_id, text=full_msg, parse_mode="HTML", disable_web_page_preview=True)
        except Exception:
            try:
                context.bot.send_message(chat_id=chat_id, text=html.unescape(full_msg))
            except Exception:
                logger.exception("Failed to send combined notify message.")
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "main_menu") or "", reply_markup=main_reply_kb(lang, chat_id))
        return

    # === Докс 6 (отдельная кнопка для вводного курса) ===
    docs6_label = get_text(lang, "docs6_title") or ("Докс 6" if lang=="ru" else "Докс 6")
    if text == docs6_label:
        # brief description (from locales)
        brief = get_text(lang, "intro_brief") or ""
        if brief:
            context.bot.send_message(chat_id=chat_id, text=brief, reply_markup=ReplyKeyboardRemove())

        # find and send 06_documents file
        doc_path = find_intro_doc(lang)
        if doc_path:
            try:
                with open(doc_path, "rb") as df:
                    context.bot.send_document(chat_id=chat_id, document=df, filename=doc_path.name)
            except Exception:
                logger.exception("Failed to send docs6 file %s", doc_path)
                context.bot.send_message(chat_id=chat_id, text=get_text(lang, "file_send_error") or ("Не удалось отправить файл." if lang=="ru" else "Файлды жіберу мүмкін болмады."))
        else:
            context.bot.send_message(chat_id=chat_id, text=get_text(lang, "intro_doc_missing") or "")

        # confirmation keyboard
        context.bot.send_message(chat_id=chat_id, text=get_text(lang, "confirm_prompt_intro") or "", reply_markup=intro_flow_kb(lang))
        return

    # === Ознакомление с файлами ===
    if text == get_text(lang, "files_title"):
        # NOTE: files flow no longer includes intro logic — intro is separate via docs6 button
        files = get_sorted_files_for_lang(lang)
        if not files:
            context.bot.send_message(
                chat_id=chat_id,
                text=get_text(lang, "files_not_found") or ("Файлы не найдены." if lang=="ru" else "Файлдар табылған жоқ."),
                reply_markup=main_reply_kb(lang, chat_id)
            )
            return

        intro_text = get_text(lang, "files_intro")
        if not intro_text:
            intro_text = (
                (get_text("ru", "files_intro") or "Ознакомление с внутренними нормативными актами и документами Университета. Пожалуйста, внимательно изучите каждый документ и подтвердите ознакомление.")
                + "\n\n"
                + (get_text("kz", "files_intro") or "Университеттің ішкі нормативтік актілері мен құжаттарымен танысу. Әрбір құжатты мұқият оқып, танысқаныңызды растаңыз.")
            )

        context.bot.send_message(chat_id=chat_id, text=intro_text, reply_markup=ReplyKeyboardRemove())
        send_file_at_index(chat_id, lang, 0, context)
        return

    # === Неизвестная команда ===
    context.bot.send_message(
        chat_id=chat_id,
        text=get_text(lang, "unknown_command") or get_text(lang, "main_menu") or ("Главное меню" if lang=="ru" else "Негізгі мәзір"),
        reply_markup=main_reply_kb(lang, chat_id)
    )

def export_confirmations(update: Update, context: CallbackContext):
    uid = update.effective_user.id
    if not ADMIN_ID or str(uid) != str(ADMIN_ID):
        context.bot.send_message(chat_id=update.effective_chat.id, text="Access denied.")
        return
    cursor.execute("SELECT chat_id, lang, timestamp_confirm FROM users WHERE confirmed_docs=1")
    rows = cursor.fetchall()
    csv_path = RECEIPTS_DIR / "confirmations_export.csv"
    with open(csv_path, "w", encoding="utf-8") as cf:
        cf.write("chat_id,lang,timestamp_confirm\n")
        for r in rows:
            cf.write(",".join([str(x) for x in r]) + "\n")
    with open(csv_path, "rb") as cf:
        context.bot.send_document(chat_id=update.effective_chat.id, document=cf)

# Error handler for dispatcher
def error_handler(update, context):
    logger.exception("Update caused error: %s", context.error)

# === MAIN ===
def main():
    # Set larger timeouts to improve reliability for big files
    request_kwargs = {
        "connect_timeout": 20,
        "read_timeout": 120,
        "con_pool_size": 8
    }

    try:
        bot = Bot(BOT_TOKEN, request=Request(**request_kwargs))
        bot.get_me()
    except Exception as e:
        logger.exception("Failed to validate BOT_TOKEN: %s", e)
        raise SystemExit("BOT_TOKEN validation failed. Check your token and environment.")

    updater = Updater(token=BOT_TOKEN, use_context=True, request_kwargs=request_kwargs)
    dp = updater.dispatcher

    dp.add_handler(CommandHandler("start", start))
    dp.add_handler(CommandHandler("export_confirmations", export_confirmations))
    dp.add_handler(CallbackQueryHandler(callback_handler))
    dp.add_handler(MessageHandler(Filters.text & ~Filters.command, text_handler))
    dp.add_error_handler(error_handler)

    logger.info("Bot started")
    updater.start_polling()
    updater.idle()

if __name__ == "__main__":
    main()

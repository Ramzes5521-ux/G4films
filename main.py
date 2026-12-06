
import os
import json
import uuid
import hmac
import hashlib
import sqlite3
import threading
import logging
import math
import time

from urllib.parse import parse_qsl, urlparse

from flask import Flask, request, jsonify
from flask_cors import CORS

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = "G4filmsBot"

DB = os.getenv("DATABASE_PATH", "g4films.db")
INIT_DATA_MAX_AGE = 86400
MAX_SIGNAL_SIZE = 60000

web = Flask(__name__)

CORS(
    web,
    origins=["https://ramzes5521-ux.github.io"],
    allow_headers=["Content-Type", "X-Telegram-Init-Data"],
    methods=["GET", "POST", "OPTIONS"]
)


# ---------------- DATABASE ----------------

def database():
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with database() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS rooms (
            code TEXT PRIMARY KEY,
            owner INTEGER,
            name TEXT,
            private INTEGER DEFAULT 0,
            password TEXT DEFAULT '',
            movie TEXT DEFAULT '',
            playing INTEGER DEFAULT 0,
            position REAL DEFAULT 0,
            updated REAL
        );

        CREATE TABLE IF NOT EXISTS members (
            room TEXT,
            user_id INTEGER,
            username TEXT,
            PRIMARY KEY(room, user_id)
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room TEXT,
            user_id INTEGER,
            type TEXT,
            data TEXT,
            created TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_events_room_id
        ON events(room, id);

        CREATE INDEX IF NOT EXISTS idx_members_room
        ON members(room);
        """)


# ---------------- TELEGRAM AUTH ----------------

def telegram_user():
    init_data = request.headers.get(
        "X-Telegram-Init-Data", ""
    )

    if not TOKEN or not init_data:
        return None

    try:
        pairs = parse_qsl(
            init_data,
            keep_blank_values=True
        )

        values = dict(pairs)

        received_hash = values.pop("hash", None)

        if not received_hash:
            return None

        check_string = "\n".join(
            f"{key}={value}"
            for key, value in sorted(values.items())
        )

        secret = hmac.new(
            b"WebAppData",
            TOKEN.encode(),
            hashlib.sha256
        ).digest()

        calculated_hash = hmac.new(
            secret,
            check_string.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(
            calculated_hash,
            received_hash
        ):
            logging.warning("Invalid Telegram signature")
            return None

        auth_date = int(values.get("auth_date", "0"))
        now = int(time.time())

        if auth_date <= 0:
            return None

        if auth_date > now + 30:
            return None

        if now - auth_date > INIT_DATA_MAX_AGE:
            return None

        user_data = json.loads(values["user"])

        if not isinstance(user_data, dict):
            return None

        if not isinstance(user_data.get("id"), int):
            return None

        return user_data

    except Exception:
        logging.warning("Telegram authorization failed")
        return None


def authorized():
    return telegram_user()


# ---------------- HELPERS ----------------

def is_member(db, code, user_id):
    return db.execute(
        """
        SELECT 1 FROM members
        WHERE room=? AND user_id=?
        """,
        (code, user_id)
    ).fetchone() is not None


def add_event(db, code, user_id, event_type, data):
    db.execute(
        """
        INSERT INTO events(room,user_id,type,data)
        VALUES(?,?,?,?)
        """,
        (
            code,
            user_id,
            event_type,
            json.dumps(data, ensure_ascii=False)
        )
    )


def valid_movie_url(url):
    if not isinstance(url, str):
        return False

    if not url or len(url) > 2000:
        return False

    try:
        parsed = urlparse(url)

        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.netloc)
        )
    except Exception:
        return False


def error(message, code):
    return jsonify({"error": message}), code


# ---------------- WEB PAGES ----------------

@web.route("/")
def home():
    return "G4films API is running!"


@web.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "app": "G4films"
    })


# ---------------- ROOMS ----------------

@web.route("/api/rooms", methods=["GET", "POST"])
def rooms_api():
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    user_id = user["id"]

    with database() as db:

        if request.method == "POST":

            data = request.get_json(silent=True) or {}

            name = str(
                data.get("name", "Комната G4films")
            ).strip()[:60]

            if not name:
                name = "Комната G4films"

            private = 1 if data.get("private") else 0
            password = str(data.get("password", ""))

            if private and not password:
                return error(
                    "Для приватной комнаты нужен пароль",
                    400
                )

            if len(password) > 200:
                return error("Слишком длинный пароль", 400)

            password_hash = (
                hashlib.sha256(
                    password.encode()
                ).hexdigest()
                if private else ""
            )

            code = uuid.uuid4().hex[:8]

            db.execute(
                """
                INSERT INTO rooms
                (code,owner,name,private,password,updated)
                VALUES(?,?,?,?,?,?)
                """,
                (
                    code,
                    user_id,
                    name,
                    private,
                    password_hash,
                    time.time()
                )
            )

            db.execute(
                """
                INSERT INTO members
                (room,user_id,username)
                VALUES(?,?,?)
                """,
                (
                    code,
                    user_id,
                    user.get("first_name", "Участник")
                )
            )

            add_event(
                db,
                code,
                user_id,
                "room_created",
                {"name": name}
            )

            return jsonify({
                "code": code,
                "name": name,
                "invite": (
                    f"https://t.me/{BOT_USERNAME}"
                    f"?startapp=join_{code}"
                )
            })

        rows = db.execute(
            """
            SELECT code,name,owner
            FROM rooms
            WHERE private=0
            ORDER BY updated DESC
            LIMIT 50
            """
        ).fetchall()

        return jsonify([
            dict(row) for row in rows
        ])


@web.route("/api/rooms/<code>/join", methods=["POST"])
def join_room(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = request.get_json(silent=True) or {}
    password = str(data.get("password", ""))

    with database() as db:

        room = db.execute(
            "SELECT * FROM rooms WHERE code=?",
            (code,)
        ).fetchone()

        if not room:
            return error("Комната не найдена", 404)

        if room["private"]:
            supplied = hashlib.sha256(
                password.encode()
            ).hexdigest()

            if not hmac.compare_digest(
                supplied,
                room["password"]
            ):
                return error("Неверный пароль", 403)

        already_member = is_member(
            db,
            code,
            user["id"]
        )

        if not already_member:
            db.execute(
                """
                INSERT INTO members
                (room,user_id,username)
                VALUES(?,?,?)
                """,
                (
                    code,
                    user["id"],
                    user.get("first_name", "Участник")
                )
            )

            add_event(
                db,
                code,
                user["id"],
                "joined",
                {
                    "name": user.get(
                        "first_name",
                        "Участник"
                    )
                }
            )

        return jsonify({
            "joined": True,
            "code": code
        })


@web.route("/api/rooms/<code>", methods=["GET"])
def room_info(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    with database() as db:

        room = db.execute(
            "SELECT * FROM rooms WHERE code=?",
            (code,)
        ).fetchone()

        if not room:
            return error("Комната не найдена", 404)

        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        members = db.execute(
            """
            SELECT user_id,username
            FROM members
            WHERE room=?
            """,
            (code,)
        ).fetchall()

        return jsonify({
            "code": code,
            "name": room["name"],
            "movie": room["movie"],
            "playing": room["playing"],
            "position": room["position"],
            "members": [
                dict(member) for member in members
            ]
        })


# ---------------- MOVIE ----------------

@web.route("/api/rooms/<code>/movie", methods=["POST"])
def set_movie(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = request.get_json(silent=True) or {}
    movie = data.get("url", "")

    if not valid_movie_url(movie):
        return error("Некорректная ссылка на фильм", 400)

    with database() as db:

        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        db.execute(
            """
            UPDATE rooms
            SET movie=?,
                playing=0,
                position=0,
                updated=?
            WHERE code=?
            """,
            (movie, time.time(), code)
        )

        add_event(
            db,
            code,
            user["id"],
            "movie",
            {"url": movie}
        )

        return jsonify({"saved": True})


# ---------------- PLAYBACK ----------------

@web.route("/api/rooms/<code>/playback", methods=["POST"])
def playback(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = request.get_json(silent=True) or {}

    try:
        position = float(data.get("position", 0))

        if not math.isfinite(position):
            raise ValueError()

        position = max(0, min(position, 86400))

    except (ValueError, TypeError):
        return error("Некорректная позиция видео", 400)

    playing = 1 if data.get("playing") else 0

    with database() as db:

        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        db.execute(
            """
            UPDATE rooms
            SET playing=?,
                position=?,
                updated=?
            WHERE code=?
            """,
            (
                playing,
                position,
                time.time(),
                code
            )
        )

        add_event(
            db,
            code,
            user["id"],
            "playback",
            {
                "playing": playing,
                "position": position
            }
        )

        return jsonify({"saved": True})


# ---------------- CHAT ----------------

@web.route("/api/rooms/<code>/chat", methods=["POST"])
def chat(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()

    if not message or len(message) > 2000:
        return error("Некорректное сообщение", 400)

    with database() as db:

        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        add_event(
            db,
            code,
            user["id"],
            "chat",
            {
                "name": user.get(
                    "first_name",
                    "Участник"
                ),
                "message": message
            }
        )

        return jsonify({"sent": True})


# ---------------- EVENTS ----------------

@web.route("/api/rooms/<code>/events", methods=["GET"])
def get_events(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    try:
        since = max(
            0,
            int(request.args.get("since", 0))
        )
    except (ValueError, TypeError):
        return error("Invalid cursor", 400)

    with database() as db:

        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        rows = db.execute(
            """
            SELECT id,user_id,type,data
            FROM events
            WHERE room=? AND id>?
            ORDER BY id ASC
            LIMIT 100
            """,
            (code, since)
        ).fetchall()

        result = []

        for row in rows:
            try:
                event_data = json.loads(row["data"])
            except (ValueError, TypeError):
                event_data = {}

            result.append({
                "id": row["id"],
                "user_id": row["user_id"],
                "type": row["type"],
                "data": event_data
            })

        return jsonify(result)


# ---------------- WEBRTC SIGNALING ----------------

@web.route("/api/rooms/<code>/signal", methods=["POST"])
def signal(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = request.get_json(silent=True) or {}

    try:
        target = int(data["target"])
    except (KeyError, ValueError, TypeError):
        return error("Invalid target", 400)

    signal_data = data.get("signal")

    if not isinstance(signal_data, dict):
        return error("Invalid signal", 400)

    try:
        signal_json = json.dumps(signal_data)

        if len(signal_json.encode("utf-8")) > MAX_SIGNAL_SIZE:
            return error("Слишком большой сигнал", 413)

    except (TypeError, ValueError):
        return error("Некорректный сигнал", 400)

    signal_type = signal_data.get("type")

    if signal_type not in ("ice", "description"):
        return error("Неизвестный тип сигнала", 400)

    if signal_type == "description":
        description = signal_data.get("description")

        if not isinstance(description, dict):
            return error("Некорректное описание соединения", 400)

        if description.get("type") not in ("offer", "answer"):
            return error("Некорректный SDP", 400)

        if not isinstance(description.get("sdp"), str):
            return error("SDP отсутствует", 400)

    if signal_type == "ice":
        candidate = signal_data.get("candidate")

        if not isinstance(candidate, dict):
            return error("Некорректный ICE candidate", 400)

    with database() as db:

        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        if not is_member(db, code, target):
            return error("Участник не найден", 404)

        if target == user["id"]:
            return error("Нельзя отправить сигнал самому себе", 400)

        add_event(
            db,
            code,
            user["id"],
            "signal",
            {
                "target": target,
                "signal": signal_data
            }
        )

        return jsonify({"sent": True})


# ---------------- TELEGRAM BOT ----------------

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "🎬 Добро пожаловать в G4films!\n\n"
        "Открывай наше Mini App через кнопку Open App "
        "в профиле бота.\n\n"
        "/room — информация о комнатах\n"
        "/help — помощь"
    )


async def room_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "🍿 Создавай комнаты и приглашай друзей "
        "в Mini App G4films."
    )


async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "🎬 G4films\n\n"
        "/start — запуск бота\n"
        "/room — информация о комнатах\n"
        "/help — помощь\n\n"
        "Для просмотра открой Mini App."
    )


# ---------------- START SERVER ----------------

def run_web():
    web.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080)),
        debug=False,
        use_reloader=False,
        threaded=True
    )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан")

    init_db()

    threading.Thread(
        target=run_web,
        daemon=True
    ).start()

    bot = Application.builder().token(TOKEN).build()

    bot.add_handler(CommandHandler("start", start))
    bot.add_handler(CommandHandler("room", room_command))
    bot.add_handler(CommandHandler("help", help_command))

    logging.info("G4films bot starting")

    bot.run_polling()


if __name__ == "__main__":
    main()

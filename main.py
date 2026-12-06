
import os
import json
import uuid
import hmac
import hashlib
import sqlite3
import threading
import logging
from urllib.parse import parse_qsl

from flask import Flask, request, jsonify
from flask_cors import CORS
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = "G4filmsBot"
DB = "g4films.db"

web = Flask(__name__)
CORS(web, origins=["https://ramzes5521-ux.github.io"])


def database():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with database() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS rooms (
            code TEXT PRIMARY KEY,
            owner INTEGER,
            name TEXT,
            private INTEGER,
            password TEXT,
            movie TEXT,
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
        """)


def telegram_user():
    init_data = request.headers.get(
        "X-Telegram-Init-Data", ""
    )

    if not TOKEN or not init_data:
        return None

    try:
        values = dict(parse_qsl(
            init_data,
            keep_blank_values=True
        ))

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
            return None

        user_data = json.loads(values["user"])
        return user_data

    except Exception:
        logging.exception("Telegram authorization error")
        return None


def authorized():
    user = telegram_user()

    if not user:
        return None

    return user


def is_member(db, code, user_id):
    return db.execute(
        "SELECT 1 FROM members WHERE room=? AND user_id=?",
        (code, user_id)
    ).fetchone() is not None


def add_event(db, code, user_id, event_type, data):
    db.execute(
        """INSERT INTO events(room,user_id,type,data)
        VALUES(?,?,?,?)""",
        (code, user_id, event_type, json.dumps(data))
    )


@web.route("/")
def home():
    return "G4films API is running!"


@web.route("/health")
def health():
    return jsonify({"status": "ok"})


@web.route("/api/rooms", methods=["GET", "POST"])
def rooms_api():
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    user_id = user["id"]

    with database() as db:
        if request.method == "POST":
            data = request.get_json(silent=True) or {}

            code = uuid.uuid4().hex[:8]
            name = str(data.get("name", "Комната G4films"))[:60]
            private = 1 if data.get("private") else 0
            password = str(data.get("password", ""))

            if private and not password:
                return jsonify({
                    "error": "Для приватной комнаты нужен пароль"
                }), 400

            password_hash = (
                hashlib.sha256(password.encode()).hexdigest()
                if private else ""
            )

            db.execute("""
                INSERT INTO rooms
                (code,owner,name,private,password,updated)
                VALUES(?,?,?,?,?,strftime('%s','now'))
            """, (
                code, user_id, name, private,
                password_hash
            ))

            db.execute("""
                INSERT INTO members(room,user_id,username)
                VALUES(?,?,?)
            """, (
                code, user_id,
                user.get("first_name", "Участник")
            ))

            add_event(db, code, user_id, "room_created", {
                "name": name
            })

            return jsonify({
                "code": code,
                "name": name,
                "invite": f"https://t.me/{BOT_USERNAME}?start=join_{code}"
            })

        rows = db.execute("""
            SELECT code,name,owner
            FROM rooms
            WHERE private=0
            ORDER BY updated DESC
            LIMIT 50
        """).fetchall()

        return jsonify([dict(row) for row in rows])


@web.route("/api/rooms/<code>/join", methods=["POST"])
def join_room(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    password = str(data.get("password", ""))

    with database() as db:
        room = db.execute(
            "SELECT * FROM rooms WHERE code=?",
            (code,)
        ).fetchone()

        if not room:
            return jsonify({"error": "Комната не найдена"}), 404

        if room["private"]:
            supplied = hashlib.sha256(
                password.encode()
            ).hexdigest()

            if not hmac.compare_digest(
                supplied, room["password"]
            ):
                return jsonify({"error": "Неверный пароль"}), 403

        db.execute("""
            INSERT OR IGNORE INTO members
            (room,user_id,username)
            VALUES(?,?,?)
        """, (
            code,
            user["id"],
            user.get("first_name", "Участник")
        ))

        add_event(db, code, user["id"], "joined", {
            "name": user.get("first_name", "Участник")
        })

        return jsonify({"joined": True, "code": code})


@web.route("/api/rooms/<code>", methods=["GET"])
def room_info(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    with database() as db:
        room = db.execute(
            "SELECT * FROM rooms WHERE code=?",
            (code,)
        ).fetchone()

        if not room or not is_member(db, code, user["id"]):
            return jsonify({"error": "Нет доступа"}), 403

        members = db.execute(
            "SELECT user_id,username FROM members WHERE room=?",
            (code,)
        ).fetchall()

        return jsonify({
            "code": code,
            "name": room["name"],
            "movie": room["movie"],
            "playing": room["playing"],
            "position": room["position"],
            "members": [dict(m) for m in members]
        })


@web.route("/api/rooms/<code>/movie", methods=["POST"])
def set_movie(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    movie = str(data.get("url", ""))[:2000]

    with database() as db:
        if not is_member(db, code, user["id"]):
            return jsonify({"error": "Нет доступа"}), 403

        db.execute(
            "UPDATE rooms SET movie=?,updated=strftime('%s','now') WHERE code=?",
            (movie, code)
        )

        add_event(db, code, user["id"], "movie", {
            "url": movie
        })

        return jsonify({"saved": True})


@web.route("/api/rooms/<code>/playback", methods=["POST"])
def playback(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    playing = 1 if data.get("playing") else 0
    position = max(0, float(data.get("position", 0)))

    with database() as db:
        if not is_member(db, code, user["id"]):
            return jsonify({"error": "Нет доступа"}), 403

        db.execute("""
            UPDATE rooms
            SET playing=?,position=?,updated=strftime('%s','now')
            WHERE code=?
        """, (playing, position, code))

        add_event(db, code, user["id"], "playback", {
            "playing": playing,
            "position": position
        })

        return jsonify({"saved": True})


@web.route("/api/rooms/<code>/chat", methods=["POST"])
def chat(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()

    if not message or len(message) > 2000:
        return jsonify({"error": "Некорректное сообщение"}), 400

    with database() as db:
        if not is_member(db, code, user["id"]):
            return jsonify({"error": "Нет доступа"}), 403

        add_event(db, code, user["id"], "chat", {
            "name": user.get("first_name", "Участник"),
            "message": message
        })

        return jsonify({"sent": True})


@web.route("/api/rooms/<code>/events", methods=["GET"])
def get_events(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    try:
        since = max(0, int(request.args.get("since", 0)))
    except ValueError:
        return jsonify({"error": "Invalid cursor"}), 400

    with database() as db:
        if not is_member(db, code, user["id"]):
            return jsonify({"error": "Нет доступа"}), 403

        rows = db.execute("""
            SELECT id,user_id,type,data
            FROM events
            WHERE room=? AND id>?
            ORDER BY id ASC
            LIMIT 100
        """, (code, since)).fetchall()

        return jsonify([{
            "id": row["id"],
            "user_id": row["user_id"],
            "type": row["type"],
            "data": json.loads(row["data"])
        } for row in rows])


@web.route("/api/rooms/<code>/signal", methods=["POST"])
def signal(code):
    user = authorized()

    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}

    try:
        target = int(data["target"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"error": "Invalid target"}), 400

    signal_data = data.get("signal")

    if not isinstance(signal_data, dict):
        return jsonify({"error": "Invalid signal"}), 400

    with database() as db:
        if not is_member(db, code, user["id"]):
            return jsonify({"error": "Нет доступа"}), 403

        if not is_member(db, code, target):
            return jsonify({"error": "Участник не найден"}), 404

        add_event(db, code, user["id"], "signal", {
            "target": target,
            "signal": signal_data
        })

        return jsonify({"sent": True})


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 Добро пожаловать в G4films!\n\n"
        "Открывай наше Mini App для просмотра фильмов.\n"
        "/room — создать комнату\n"
        "/help — помощь"
    )


async def room_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Создавай комнаты в Mini App G4films."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🍿 G4films\n"
        "/start — запуск\n"
        "/room — комнаты\n"
        "/help — помощь"
    )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан")

    init_db()

    bot = Application.builder().token(TOKEN).build()
    bot.add_handler(CommandHandler("start", start))
    bot.add_handler(CommandHandler("room", room_command))
    bot.add_handler(CommandHandler("help", help_command))

    threading.Thread(
        target=lambda: web.run(
            host="0.0.0.0",
            port=int(os.environ.get("PORT", 8080)),
            debug=False,
            use_reloader=False
        ),
        daemon=True
    ).start()

    bot.run_polling()


if __name__ == "__main__":
    main()

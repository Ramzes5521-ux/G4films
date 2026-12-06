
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
ADMIN_IDS = {6000223010}

DB = os.getenv("DATABASE_PATH", "g4films.db")
INIT_DATA_MAX_AGE = 86400
MAX_SIGNAL_SIZE = 60000

web = Flask(__name__)

CORS(
    web,
    origins=["https://ramzes5521-ux.github.io"],
    allow_headers=["Content-Type", "X-Telegram-Init-Data"],
    methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]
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

        CREATE TABLE IF NOT EXISTS catalog (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            genre TEXT DEFAULT '',
            poster TEXT DEFAULT '',
            url TEXT NOT NULL,
            created_by INTEGER,
            created REAL
        );

        CREATE INDEX IF NOT EXISTS idx_events_room_id
        ON events(room, id);

        CREATE INDEX IF NOT EXISTS idx_members_room
        ON members(room);

        CREATE INDEX IF NOT EXISTS idx_catalog_title
        ON catalog(title);
        """)


# ---------------- AUTH ----------------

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

        auth_date = int(values.get("auth_date", "0"))
        now = int(time.time())

        if auth_date <= 0 or auth_date > now + 30:
            return None

        if now - auth_date > INIT_DATA_MAX_AGE:
            return None

        user = json.loads(values["user"])

        if not isinstance(user, dict):
            return None

        if not isinstance(user.get("id"), int):
            return None

        return user

    except Exception:
        logging.warning("Telegram authorization failed")
        return None


def authorized():
    return telegram_user()


def is_admin(user):
    return bool(user and user["id"] in ADMIN_IDS)


def admin_required(user):
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    if not is_admin(user):
        return jsonify({"error": "Недостаточно прав"}), 403

    return None


# ---------------- HELPERS ----------------

def error(message, code):
    return jsonify({"error": message}), code


def is_member(db, code, user_id):
    return db.execute(
        "SELECT 1 FROM members WHERE room=? AND user_id=?",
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


def valid_url(url):
    if not isinstance(url, str) or not url or len(url) > 2000:
        return False

    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def json_body():
    return request.get_json(silent=True) or {}


# ---------------- PAGES ----------------

@web.route("/")
def home():
    return "G4films API is running!"


@web.route("/health")
def health():
    return jsonify({"status": "ok", "app": "G4films"})


# ---------------- USER ----------------

@web.route("/api/me")
def me():
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    return jsonify({
        "id": user["id"],
        "name": user.get("first_name", "Участник"),
        "username": user.get("username", ""),
        "is_admin": is_admin(user)
    })


# ---------------- CATALOG ----------------

@web.route("/api/catalog", methods=["GET"])
def catalog_list():
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    search = request.args.get("q", "").strip()[:100]
    genre = request.args.get("genre", "").strip()[:60]

    query = """
        SELECT id,title,description,genre,poster,url,created
        FROM catalog
        WHERE 1=1
    """
    params = []

    if search:
        query += " AND title LIKE ?"
        params.append("%" + search + "%")

    if genre:
        query += " AND genre=?"
        params.append(genre)

    query += " ORDER BY created DESC LIMIT 300"

    with database() as db:
        rows = db.execute(query, params).fetchall()

        genres = db.execute(
            """
            SELECT DISTINCT genre FROM catalog
            WHERE genre!=''
            ORDER BY genre
            """
        ).fetchall()

    return jsonify({
        "movies": [dict(row) for row in rows],
        "genres": [row["genre"] for row in genres]
    })


@web.route("/api/catalog", methods=["POST"])
def catalog_add():
    user = authorized()
    denied = admin_required(user)

    if denied:
        return denied

    data = json_body()

    title = str(data.get("title", "")).strip()[:150]
    description = str(data.get("description", "")).strip()[:2000]
    genre = str(data.get("genre", "")).strip()[:60]
    poster = str(data.get("poster", "")).strip()
    url = data.get("url", "")

    if not title:
        return error("Укажи название фильма", 400)

    if not valid_url(url):
        return error("Некорректная ссылка на фильм", 400)

    if poster and not valid_url(poster):
        return error("Некорректная ссылка на постер", 400)

    with database() as db:
        cursor = db.execute(
            """
            INSERT INTO catalog
            (title,description,genre,poster,url,created_by,created)
            VALUES(?,?,?,?,?,?,?)
            """,
            (
                title,
                description,
                genre,
                poster,
                url,
                user["id"],
                time.time()
            )
        )

        movie_id = cursor.lastrowid

    return jsonify({
        "added": True,
        "id": movie_id
    }), 201


@web.route("/api/catalog/<int:movie_id>", methods=["PUT"])
def catalog_edit(movie_id):
    user = authorized()
    denied = admin_required(user)

    if denied:
        return denied

    data = json_body()

    title = str(data.get("title", "")).strip()[:150]
    description = str(data.get("description", "")).strip()[:2000]
    genre = str(data.get("genre", "")).strip()[:60]
    poster = str(data.get("poster", "")).strip()
    url = data.get("url", "")

    if not title or not valid_url(url):
        return error("Проверь название и ссылку", 400)

    if poster and not valid_url(poster):
        return error("Некорректная ссылка на постер", 400)

    with database() as db:
        cursor = db.execute(
            """
            UPDATE catalog
            SET title=?,description=?,genre=?,poster=?,url=?
            WHERE id=?
            """,
            (
                title,
                description,
                genre,
                poster,
                url,
                movie_id
            )
        )

        if cursor.rowcount == 0:
            return error("Фильм не найден", 404)

    return jsonify({"updated": True})


@web.route("/api/catalog/<int:movie_id>", methods=["DELETE"])
def catalog_delete(movie_id):
    user = authorized()
    denied = admin_required(user)

    if denied:
        return denied

    with database() as db:
        cursor = db.execute(
            "DELETE FROM catalog WHERE id=?",
            (movie_id,)
        )

        if cursor.rowcount == 0:
            return error("Фильм не найден", 404)

    return jsonify({"deleted": True})


# ---------------- ROOMS ----------------

@web.route("/api/rooms", methods=["GET", "POST"])
def rooms_api():
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    with database() as db:
        if request.method == "POST":
            data = json_body()

            name = str(
                data.get("name", "Комната G4films")
            ).strip()[:60] or "Комната G4films"

            private = 1 if data.get("private") else 0
            password = str(data.get("password", ""))

            if private and not password:
                return error("Для приватной комнаты нужен пароль", 400)

            if len(password) > 200:
                return error("Слишком длинный пароль", 400)

            password_hash = (
                hashlib.sha256(password.encode()).hexdigest()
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
                    user["id"],
                    name,
                    private,
                    password_hash,
                    time.time()
                )
            )

            db.execute(
                """
                INSERT INTO members(room,user_id,username)
                VALUES(?,?,?)
                """,
                (
                    code,
                    user["id"],
                    user.get("first_name", "Участник")
                )
            )

            add_event(db, code, user["id"], "room_created", {
                "name": name
            })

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

        return jsonify([dict(row) for row in rows])


@web.route("/api/rooms/<code>/join", methods=["POST"])
def join_room(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = json_body()
    password = str(data.get("password", ""))

    with database() as db:
        room = db.execute(
            "SELECT * FROM rooms WHERE code=?",
            (code,)
        ).fetchone()

        if not room:
            return error("Комната не найдена", 404)

        if room["private"]:
            supplied = hashlib.sha256(password.encode()).hexdigest()

            if not hmac.compare_digest(supplied, room["password"]):
                return error("Неверный пароль", 403)

        if not is_member(db, code, user["id"]):
            db.execute(
                """
                INSERT INTO members(room,user_id,username)
                VALUES(?,?,?)
                """,
                (
                    code,
                    user["id"],
                    user.get("first_name", "Участник")
                )
            )

            add_event(db, code, user["id"], "joined", {
                "name": user.get("first_name", "Участник")
            })

    return jsonify({"joined": True, "code": code})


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


# ---------------- ROOM MOVIE ----------------

@web.route("/api/rooms/<code>/movie", methods=["POST"])
def set_movie(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    movie = json_body().get("url", "")

    if not valid_url(movie):
        return error("Некорректная ссылка на фильм", 400)

    with database() as db:
        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        db.execute(
            """
            UPDATE rooms
            SET movie=?,playing=0,position=0,updated=?
            WHERE code=?
            """,
            (movie, time.time(), code)
        )

        add_event(db, code, user["id"], "movie", {"url": movie})

    return jsonify({"saved": True})


# ---------------- PLAYBACK ----------------

@web.route("/api/rooms/<code>/playback", methods=["POST"])
def playback(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = json_body()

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
            SET playing=?,position=?,updated=?
            WHERE code=?
            """,
            (playing, position, time.time(), code)
        )

        add_event(db, code, user["id"], "playback", {
            "playing": playing,
            "position": position
        })

    return jsonify({"saved": True})


# ---------------- CHAT ----------------

@web.route("/api/rooms/<code>/chat", methods=["POST"])
def chat(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    message = str(json_body().get("message", "")).strip()

    if not message or len(message) > 2000:
        return error("Некорректное сообщение", 400)

    with database() as db:
        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        add_event(db, code, user["id"], "chat", {
            "name": user.get("first_name", "Участник"),
            "message": message
        })

    return jsonify({"sent": True})


# ---------------- EVENTS ----------------

@web.route("/api/rooms/<code>/events", methods=["GET"])
def get_events(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    try:
        since = max(0, int(request.args.get("since", 0)))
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


# ---------------- WEBRTC ----------------

@web.route("/api/rooms/<code>/signal", methods=["POST"])
def signal(code):
    user = authorized()

    if not user:
        return error("Unauthorized", 401)

    data = json_body()

    try:
        target = int(data["target"])
    except (KeyError, ValueError, TypeError):
        return error("Invalid target", 400)

    signal_data = data.get("signal")

    if not isinstance(signal_data, dict):
        return error("Invalid signal", 400)

    try:
        encoded = json.dumps(signal_data)

        if len(encoded.encode("utf-8")) > MAX_SIGNAL_SIZE:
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
        if not isinstance(signal_data.get("candidate"), dict):
            return error("Некорректный ICE candidate", 400)

    with database() as db:
        if not is_member(db, code, user["id"]):
            return error("Нет доступа", 403)

        if not is_member(db, code, target):
            return error("Участник не найден", 404)

        if target == user["id"]:
            return error("Нельзя отправить сигнал самому себе", 400)

        add_event(db, code, user["id"], "signal", {
            "target": target,
            "signal": signal_data
        })

    return jsonify({"sent": True})


# ---------------- TELEGRAM BOT ----------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 Добро пожаловать в G4films!\n\n"
        "Открывай Mini App через кнопку Open App "
        "в профиле бота.\n\n"
        "/room — комнаты\n"
        "/help — помощь"
    )


async def room_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🍿 Создавай комнаты и приглашай друзей "
        "в Mini App G4films."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 G4films\n"
        "/start — запуск\n"
        "/room — комнаты\n"
        "/help — помощь"
    )


# ---------------- START ----------------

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

    logging.info("G4films starting")

    bot.run_polling()


if __name__ == "__main__":
    main()

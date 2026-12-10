
import os
import json
import uuid
import hmac
import hashlib
import sqlite3
import threading
import logging
import time
import math
import asyncio

from contextlib import contextmanager
from datetime import timedelta

from livekit import api as livekit_api
from urllib.parse import parse_qsl, urlparse

from flask import Flask, request, jsonify
from flask_cors import CORS
from waitress import serve

from sources import register_source_routes

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)


# =====================================
# CONFIGURATION
# =====================================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s'
)

# Telegram Bot API URLs contain the bot token; suppress HTTP request URL logs.
logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)

TOKEN = (
    os.getenv('BOT_TOKEN')
    or os.getenv('TELEGRAM_BOT_TOKEN')
    or os.getenv('TELEGRAM_TOKEN')
    or os.getenv('TOKEN')
)

BOT_USERNAME = 'G4filmsBot'
WEBAPP_URL = os.getenv(
    'WEBAPP_URL',
    'https://ramzes5521-ux.github.io/G4films/'
).strip()
ADMIN_IDS = {6000223010}


def app_keyboard(query=''):
    url = WEBAPP_URL
    if query:
        url += ('&' if '?' in url else '?') + query
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            '🎬 Открыть G4films',
            web_app=WebAppInfo(url=url)
        )
    ]])

DB_PATH = os.getenv('DATABASE_PATH', 'g4films.db')
PORT = int(os.getenv('PORT', '8080'))


def prepare_database_path():
    """Prepare durable SQLite storage and migrate the legacy DB when available."""
    target = os.path.abspath(DB_PATH)
    target_dir = os.path.dirname(target)
    os.makedirs(target_dir, exist_ok=True)

    legacy = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'g4films.db')
    if target == os.path.abspath(legacy) or os.path.exists(target):
        return

    if not os.path.isfile(legacy):
        logging.info('No legacy SQLite database found; a new database will be initialized')
        return

    source = destination = None
    try:
        source = sqlite3.connect(legacy, timeout=30)
        destination = sqlite3.connect(target, timeout=30)
        source.backup(destination)
        destination.commit()
        logging.info('Legacy SQLite database copied to configured persistent storage')
    except Exception:
        logging.exception('Failed to migrate legacy SQLite database; refusing silent fallback')
        raise
    finally:
        if destination is not None:
            destination.close()
        if source is not None:
            source.close()

INIT_DATA_MAX_AGE = 86400

app = Flask(__name__)

CORS(
    app,
    origins=[
        'https://ramzes5521-ux.github.io'
    ],
    allow_headers=[
        'Content-Type',
        'X-Telegram-Init-Data'
    ],
    methods=[
        'GET',
        'POST',
        'PUT',
        'DELETE',
        'OPTIONS'
    ]
)


# =====================================
# DATABASE
# =====================================

@contextmanager
def db_conn():
    conn = sqlite3.connect(
        DB_PATH,
        timeout=30
    )

    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=30000')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA temp_store=MEMORY')

    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    prepare_database_path()
    with db_conn() as db:

        db.execute('PRAGMA journal_mode=WAL')

        db.executescript('''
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

        CREATE TABLE IF NOT EXISTS rooms (
            code TEXT PRIMARY KEY,
            owner INTEGER NOT NULL,
            name TEXT NOT NULL,
            private INTEGER DEFAULT 0,
            password TEXT DEFAULT '',
            movie TEXT DEFAULT '',
            playing INTEGER DEFAULT 0,
            position REAL DEFAULT 0,
            updated REAL,
            closed INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS members (
            room TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            username TEXT DEFAULT '',
            PRIMARY KEY(room, user_id),
            FOREIGN KEY(room)
                REFERENCES rooms(code)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL,
            data TEXT NOT NULL,
            created REAL
        );

        CREATE TABLE IF NOT EXISTS user_profiles (
            user_id INTEGER PRIMARY KEY,
            username TEXT DEFAULT '',
            name TEXT DEFAULT '',
            updated REAL
        );

        CREATE TABLE IF NOT EXISTS friendships (
            user1 INTEGER NOT NULL,
            user2 INTEGER NOT NULL,
            created REAL NOT NULL,
            PRIMARY KEY(user1,user2),
            CHECK(user1 < user2)
        );

        CREATE TABLE IF NOT EXISTS friend_invites (
            token TEXT PRIMARY KEY,
            inviter INTEGER NOT NULL,
            created REAL NOT NULL,
            used_by INTEGER,
            used REAL
        );

        CREATE INDEX IF NOT EXISTS idx_events_room_id
        ON events(room, id);

        CREATE INDEX IF NOT EXISTS idx_events_room_type_id
        ON events(room, type, id);

        CREATE INDEX IF NOT EXISTS idx_catalog_title
        ON catalog(title);

        CREATE INDEX IF NOT EXISTS idx_friendships_user2
        ON friendships(user2, created DESC);

        CREATE INDEX IF NOT EXISTS idx_rooms_public_updated
        ON rooms(private, closed, updated DESC);
        ''')

        migrations = {
            'catalog': {
                'description': "TEXT DEFAULT ''",
                'genre': "TEXT DEFAULT ''",
                'poster': "TEXT DEFAULT ''",
                'url': "TEXT DEFAULT ''",
                'created_by': 'INTEGER',
                'created': 'REAL'
            },
            'rooms': {
                'private': 'INTEGER DEFAULT 0',
                'password': "TEXT DEFAULT ''",
                'movie': "TEXT DEFAULT ''",
                'playing': 'INTEGER DEFAULT 0',
                'position': 'REAL DEFAULT 0',
                'updated': 'REAL',
                'closed': 'INTEGER DEFAULT 0'
            },
            'members': {
                'username': "TEXT DEFAULT ''"
            },
            'events': {
                'created': 'REAL'
            }
        }

        for table, columns in migrations.items():
            existing = {
                row['name']
                for row in db.execute(
                    f'PRAGMA table_info({table})'
                )
            }

            for column, definition in columns.items():
                if column not in existing:
                    db.execute(
                        f'ALTER TABLE {table} ADD COLUMN '
                        f'{column} {definition}'
                    )

        db.execute(
            'CREATE INDEX IF NOT EXISTS idx_events_room_id '
            'ON events(room,id)'
        )

        db.execute(
            'CREATE INDEX IF NOT EXISTS idx_catalog_title '
            'ON catalog(title)'
        )

    logging.info('G4films database initialized')


# =====================================
# HELPERS
# =====================================

def fail(message, code=400):
    return jsonify({'error': message}), code


def body():
    return request.get_json(silent=True) or {}


def valid_url(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2000
    ):
        return False

    try:
        parsed = urlparse(value)

        return (
            parsed.scheme in ('http', 'https')
            and bool(parsed.netloc)
        )
    except Exception:
        return False


def telegram_user():
    raw = request.headers.get(
        'X-Telegram-Init-Data',
        ''
    )

    if not TOKEN:
        logging.warning('Telegram auth rejected: bot_token_missing')
        return None
    if not raw:
        logging.warning('Telegram auth rejected: init_data_missing')
        return None

    try:
        pairs = parse_qsl(
            raw,
            keep_blank_values=True
        )

        if len({key for key, _ in pairs}) != len(pairs):
            return None

        values = dict(pairs)
        received = values.pop('hash', None)

        if not received:
            logging.warning('Telegram auth rejected: hash_missing')
            return None

        check = '\n'.join(
            f'{key}={value}'
            for key, value in sorted(values.items())
        )

        # Telegram Web App validation:
        # secret_key = HMAC_SHA256(key="WebAppData", message=bot_token)
        secret = hmac.new(
            b'WebAppData',
            TOKEN.encode(),
            hashlib.sha256
        ).digest()

        calculated = hmac.new(
            secret,
            check.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(
            calculated,
            received
        ):
            logging.warning(
                'Telegram auth rejected: hash_mismatch (init_data_length=%s, auth_date_present=%s, user_present=%s)',
                len(raw),
                'auth_date' in values,
                'user' in values
            )
            return None

        auth_date = int(
            values.get('auth_date', '0')
        )

        now = int(time.time())

        if (
            auth_date <= 0
            or auth_date > now + 30
            or now - auth_date > INIT_DATA_MAX_AGE
        ):
            logging.warning('Telegram auth rejected: auth_date_invalid_or_expired')
            return None

        user = json.loads(
            values.get('user', '{}')
        )

        if (
            isinstance(user, dict)
            and isinstance(user.get('id'), int)
        ):
            return user

        logging.warning('Telegram auth rejected: user_payload_invalid')
        return None

    except Exception as exc:
        logging.warning(
            'Telegram auth rejected: parse_or_validation_error (%s)',
            type(exc).__name__
        )
        return None


def require_user():
    user = telegram_user()

    if not user:
        return None, fail(
            'Открой G4films через Telegram Mini App.',
            401
        )

    return user, None


register_source_routes(app, require_user)


def is_admin(user):
    return bool(
        user
        and user.get('id') in ADMIN_IDS
    )


def member(db, code, user_id):
    return db.execute(
        '''
        SELECT 1
        FROM members
        WHERE room=? AND user_id=?
        ''',
        (code, user_id)
    ).fetchone() is not None


def event(db, code, user_id, kind, data):
    db.execute(
        '''
        INSERT INTO events(
            room,user_id,type,data,created
        )
        VALUES(?,?,?,?,?)
        ''',
        (
            code,
            user_id,
            kind,
            json.dumps(
                data,
                ensure_ascii=False
            ),
            time.time()
        )
    )


# =====================================
# GENERAL API
# =====================================

@app.get('/')
def home():
    return jsonify({
        'app': 'G4films',
        'status': 'online',
        'api': 1
    })


@app.get('/health')
def health():
    return jsonify({
        'status': 'ok',
        'app': 'G4films'
    })


@app.get('/api/me')
def me():
    user, err = require_user()

    if err:
        return err

    name = ' '.join(filter(None, [
        user.get('first_name', ''),
        user.get('last_name', '')
    ])) or 'Участник'
    username = user.get('username', '')

    with db_conn() as db:
        db.execute(
            '''
            INSERT INTO user_profiles(user_id,username,name,updated)
            VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                name=excluded.name,
                updated=excluded.updated
            ''',
            (user['id'], username, name, time.time())
        )

    return jsonify({
        'id': user['id'],
        'name': name,
        'username': username,
        'is_admin': is_admin(user)
    })


@app.get('/api/friends')
def get_friends():
    user, err = require_user()
    if err:
        return err

    with db_conn() as db:
        rows = db.execute(
            '''
            SELECT
                CASE WHEN f.user1=? THEN f.user2 ELSE f.user1 END AS friend_id,
                COALESCE(p.name, 'Пользователь G4films') AS name,
                COALESCE(p.username, '') AS username,
                f.created
            FROM friendships f
            LEFT JOIN user_profiles p
              ON p.user_id = CASE WHEN f.user1=? THEN f.user2 ELSE f.user1 END
            WHERE f.user1=? OR f.user2=?
            ORDER BY f.created DESC
            ''',
            (user['id'], user['id'], user['id'], user['id'])
        ).fetchall()

    return jsonify([dict(row) for row in rows])


@app.post('/api/friends/invite')
def create_friend_invite():
    user, err = require_user()
    if err:
        return err

    token = uuid.uuid4().hex[:24]
    with db_conn() as db:
        db.execute(
            'INSERT INTO friend_invites(token,inviter,created) VALUES(?,?,?)',
            (token, user['id'], time.time())
        )

    return jsonify({
        'token': token,
        'url': 'https://t.me/G4filmsBot?startapp=friend_' + token
    })


@app.post('/api/friends/accept')
def accept_friend_invite():
    user, err = require_user()
    if err:
        return err

    token = str(body().get('token', '')).strip()
    if not token or len(token) > 40:
        return fail('Некорректное приглашение')

    now = time.time()
    with db_conn() as db:
        invite = db.execute(
            'SELECT inviter,created,used_by FROM friend_invites WHERE token=?',
            (token,)
        ).fetchone()

        if not invite:
            return fail('Приглашение не найдено или уже недействительно', 404)
        if now - float(invite['created']) > 7 * 86400:
            return fail('Срок действия приглашения истёк', 410)
        if invite['used_by'] and int(invite['used_by']) != int(user['id']):
            return fail('Приглашение уже использовано', 409)

        inviter = int(invite['inviter'])
        if inviter == int(user['id']):
            return fail('Нельзя добавить самого себя', 400)

        first, second = sorted((inviter, int(user['id'])))
        db.execute(
            'INSERT OR IGNORE INTO friendships(user1,user2,created) VALUES(?,?,?)',
            (first, second, now)
        )
        db.execute(
            'UPDATE friend_invites SET used_by=?,used=? WHERE token=? AND used_by IS NULL',
            (user['id'], now, token)
        )

    return jsonify({'accepted': True})


@app.post('/api/friends/remove')
def remove_friend():
    user, err = require_user()
    if err:
        return err

    try:
        friend_id = int(body().get('friend_id'))
    except (TypeError, ValueError):
        return fail('Некорректный пользователь')

    if friend_id == int(user['id']):
        return fail('Нельзя удалить самого себя')

    first, second = sorted((int(user['id']), friend_id))
    with db_conn() as db:
        db.execute(
            'DELETE FROM friendships WHERE user1=? AND user2=?',
            (first, second)
        )

    return jsonify({'removed': True})


# =====================================
# CATALOG
# =====================================

@app.get('/api/catalog')
def catalog_list():
    user, err = require_user()

    if err:
        return err

    q = request.args.get(
        'q', ''
    ).strip()[:100]

    genre = request.args.get(
        'genre', ''
    ).strip()[:60]

    sql = '''
        SELECT id,title,description,genre,
               poster,url,created
        FROM catalog
        WHERE 1=1
    '''

    args = []

    if q:
        sql += '''
            AND title LIKE ?
        '''
        args.append(f'%{q}%')

    if genre:
        sql += ' AND genre=?'
        args.append(genre)

    sql += '''
        ORDER BY created DESC, id DESC
        LIMIT 300
    '''

    with db_conn() as db:
        movies = [
            dict(row)
            for row in db.execute(
                sql,
                args
            ).fetchall()
        ]

        genres = [
            row['genre']
            for row in db.execute(
                '''
                SELECT DISTINCT genre
                FROM catalog
                WHERE genre!=''
                ORDER BY genre
                '''
            ).fetchall()
        ]

    return jsonify({
        'movies': movies,
        'genres': genres
    })


def catalog_payload(data):
    title = str(
        data.get('title', '')
    ).strip()[:150]

    genre = str(
        data.get('genre', '')
    ).strip()[:60]

    description = str(
        data.get('description', '')
    ).strip()[:2000]

    poster = str(
        data.get('poster', '')
    ).strip()

    url = data.get('url', '')

    if not title:
        return None, 'Укажи название фильма'

    if not valid_url(url):
        return None, (
            'Укажи корректную ссылку на фильм (HTTP/HTTPS)'
        )

    if poster and not valid_url(poster):
        return None, 'Некорректная ссылка на постер'

    return (
        title,
        description,
        genre,
        poster,
        url
    ), None


@app.post('/api/catalog')
def catalog_add():
    user, err = require_user()

    if err:
        return err

    if not is_admin(user):
        return fail('Недостаточно прав', 403)

    values, problem = catalog_payload(body())

    if problem:
        return fail(problem)

    with db_conn() as db:
        cur = db.execute(
            '''
            INSERT INTO catalog(
                title,description,genre,poster,
                url,created_by,created
            )
            VALUES(?,?,?,?,?,?,?)
            ''',
            (
                *values,
                user['id'],
                time.time()
            )
        )

        movie_id = cur.lastrowid

    return jsonify({
        'added': True,
        'id': movie_id
    }), 201


@app.put('/api/catalog/<int:movie_id>')
def catalog_edit(movie_id):
    user, err = require_user()

    if err:
        return err

    if not is_admin(user):
        return fail('Недостаточно прав', 403)

    values, problem = catalog_payload(body())

    if problem:
        return fail(problem)

    with db_conn() as db:
        cur = db.execute(
            '''
            UPDATE catalog
            SET title=?,description=?,genre=?,
                poster=?,url=?
            WHERE id=?
            ''',
            (*values, movie_id)
        )

        if cur.rowcount == 0:
            return fail('Фильм не найден', 404)

    return jsonify({'updated': True})


@app.delete('/api/catalog/<int:movie_id>')
def catalog_delete(movie_id):
    user, err = require_user()

    if err:
        return err

    if not is_admin(user):
        return fail('Недостаточно прав', 403)

    with db_conn() as db:
        cur = db.execute(
            'DELETE FROM catalog WHERE id=?',
            (movie_id,)
        )

        if cur.rowcount == 0:
            return fail('Фильм не найден', 404)

    return jsonify({'deleted': True})


# =====================================
# LIVE VOICE ROOMS
# =====================================

VOICE_ROOM_LIMIT = 30


def livekit_settings():
    return (
        os.getenv('LIVEKIT_URL', '').strip(),
        os.getenv('LIVEKIT_API_KEY', '').strip(),
        os.getenv('LIVEKIT_API_SECRET', '').strip()
    )


def voice_room_name(code):
    # Do not expose G4films room codes or user identifiers to the media provider.
    return 'g4f_' + hashlib.sha256(str(code).encode()).hexdigest()[:32]


def voice_identity(code, user_id):
    room_key = voice_room_name(code)
    digest = hashlib.sha256(
        f'{room_key}:{int(user_id)}'.encode()
    ).hexdigest()[:24]
    return 'u_' + digest


@app.get('/api/rooms/<code>/voice/token')
def voice_token(code):
    user, err = require_user()
    if err:
        return err

    ws_url, api_key, api_secret = livekit_settings()
    if not ws_url or not api_key or not api_secret:
        return fail('Голосовая связь ещё не настроена. Попробуй позже.', 503)

    with db_conn() as db:
        room = db.execute(
            'SELECT owner,closed FROM rooms WHERE code=?',
            (code,)
        ).fetchone()
        if not room:
            return fail('Комната не найдена', 404)
        if room['closed']:
            return fail('Комната уже завершена', 410)
        if not member(db, code, user['id']):
            return fail('Сначала войди в комнату просмотра', 403)

    identity = voice_identity(code, user['id'])
    display_name = ' '.join(filter(None, [
        user.get('first_name', ''),
        user.get('last_name', '')
    ])) or user.get('username') or 'Участник'

    try:
        token = (
            livekit_api.AccessToken(api_key, api_secret)
            .with_identity(identity)
            .with_name(display_name[:80])
            .with_ttl(timedelta(minutes=20))
            .with_grants(livekit_api.VideoGrants(
                room_join=True,
                room=voice_room_name(code),
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True
            ))
            .with_room_config(livekit_api.RoomConfiguration(
                max_participants=VOICE_ROOM_LIMIT,
                empty_timeout=300
            ))
            .to_jwt()
        )
    except Exception:
        logging.exception('Voice token generation failed')
        return fail('Не удалось подготовить голосовое подключение.', 503)

    return jsonify({
        'url': ws_url,
        'token': token,
        'identity': identity,
        'name': display_name,
        'limit': VOICE_ROOM_LIMIT
    })


@app.post('/api/rooms/<code>/voice/moderate')
def voice_moderate(code):
    user, err = require_user()
    if err:
        return err

    data = body()
    action = str(data.get('action', '')).strip().lower()
    target = str(data.get('identity', '')).strip()
    track_sid = str(data.get('track_sid', '')).strip()

    if action not in ('mute', 'kick'):
        return fail('Неизвестное действие модерации')
    if not target.startswith('u_') or len(target) > 40:
        return fail('Некорректный участник')
    if action == 'mute' and (not track_sid or len(track_sid) > 128):
        return fail('Не найдена аудиодорожка участника')

    ws_url, api_key, api_secret = livekit_settings()
    if not ws_url or not api_key or not api_secret:
        return fail('Голосовая связь не настроена.', 503)

    with db_conn() as db:
        room = db.execute(
            'SELECT owner,closed FROM rooms WHERE code=?',
            (code,)
        ).fetchone()
        if not room:
            return fail('Комната не найдена', 404)
        if room['closed']:
            return fail('Комната уже завершена', 410)
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)
        if int(room['owner']) != int(user['id']):
            return fail('Управлять участниками может только ведущий', 403)

    if target == voice_identity(code, user['id']):
        return fail('Нельзя применить это действие к себе')

    api_url = ws_url.replace('wss://', 'https://').replace('ws://', 'http://')

    async def apply_voice_moderation():
        async with livekit_api.LiveKitAPI(
            url=api_url,
            api_key=api_key,
            api_secret=api_secret
        ) as lk:
            if action == 'kick':
                await lk.room.remove_participant(
                    livekit_api.RoomParticipantIdentity(
                        room=voice_room_name(code),
                        identity=target
                    )
                )
            else:
                await lk.room.mute_published_track(
                    livekit_api.MuteRoomTrackRequest(
                        room=voice_room_name(code),
                        identity=target,
                        track_sid=track_sid,
                        muted=True
                    )
                )

    try:
        asyncio.run(apply_voice_moderation())
    except Exception:
        logging.exception('Voice moderation failed')
        return fail('Не удалось выполнить действие. Участник мог уже отключиться.', 409)

    return jsonify({'ok': True, 'action': action})


# =====================================
# ROOMS
# =====================================

@app.route(
    '/api/rooms',
    methods=['GET', 'POST']
)
def rooms_api():
    user, err = require_user()

    if err:
        return err

    with db_conn() as db:

        if request.method == 'POST':
            data = body()

            name = str(
                data.get(
                    'name',
                    'Комната G4films'
                )
            ).strip()[:60] or 'Комната G4films'

            private_value = data.get(
                'private',
                False
            )

            private = (
                1 if private_value in (
                    True, 1, '1', 'true'
                )
                else 0
            )

            password = str(
                data.get('password', '')
            )

            if private and not password:
                return fail(
                    'Для приватной комнаты нужен пароль'
                )

            if len(password) > 200:
                return fail('Слишком длинный пароль')

            password_hash = (
                hashlib.sha256(
                    password.encode()
                ).hexdigest()
                if private else ''
            )

            code = uuid.uuid4().hex[:8]

            now = time.time()

            db.execute(
                '''
                INSERT INTO rooms(
                    code,owner,name,private,
                    password,updated
                )
                VALUES(?,?,?,?,?,?)
                ''',
                (
                    code,
                    user['id'],
                    name,
                    private,
                    password_hash,
                    now
                )
            )

            db.execute(
                '''
                INSERT INTO members(
                    room,user_id,username
                )
                VALUES(?,?,?)
                ''',
                (
                    code,
                    user['id'],
                    user.get(
                        'first_name',
                        'Участник'
                    )
                )
            )

            event(
                db,
                code,
                user['id'],
                'room_created',
                {'name': name}
            )

            return jsonify({
                'code': code,
                'name': name,
                'invite': (
                    f'https://t.me/{BOT_USERNAME}'
                    f'?startapp=join_{code}'
                )
            })

        rows = db.execute(
            '''
            SELECT r.code,r.name,r.owner,
                   (SELECT COUNT(*) FROM members m WHERE m.room=r.code) AS member_count
            FROM rooms r
            WHERE r.private=0 AND COALESCE(r.closed,0)=0
            ORDER BY r.updated DESC
            LIMIT 50
            '''
        ).fetchall()

        return jsonify([dict(row) for row in rows])


@app.post('/api/rooms/<code>/join')
def join_room(code):
    user, err = require_user()

    if err:
        return err

    data = body()

    with db_conn() as db:
        room = db.execute(
            'SELECT * FROM rooms WHERE code=?',
            (code,)
        ).fetchone()

        if not room:
            return fail('Комната не найдена', 404)

        if room['closed']:
            return fail('Комната уже завершена', 410)

        already_member = member(
            db,
            code,
            user['id']
        )

        if room['private'] and not already_member:
            supplied = hashlib.sha256(
                str(
                    data.get('password', '')
                ).encode()
            ).hexdigest()

            if not hmac.compare_digest(
                supplied,
                room['password']
            ):
                return fail('Неверный пароль', 403)

        if not already_member:
            db.execute(
                '''
                INSERT INTO members(
                    room,user_id,username
                )
                VALUES(?,?,?)
                ''',
                (
                    code,
                    user['id'],
                    user.get(
                        'first_name',
                        'Участник'
                    )
                )
            )

            event(
                db,
                code,
                user['id'],
                'joined',
                {
                    'user_id': user['id'],
                    'name': user.get(
                        'first_name',
                        'Участник'
                    )
                }
            )

    return jsonify({
        'joined': True,
        'code': code
    })


@app.get('/api/rooms/<code>')
def room_info(code):
    user, err = require_user()

    if err:
        return err

    with db_conn() as db:
        room = db.execute(
            'SELECT * FROM rooms WHERE code=?',
            (code,)
        ).fetchone()

        if not room:
            return fail('Комната не найдена', 404)

        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)

        members = [
            dict(row)
            for row in db.execute(
                '''
                SELECT user_id,username
                FROM members
                WHERE room=?
                ORDER BY rowid
                ''',
                (code,)
            ).fetchall()
        ]

        return jsonify({
            'code': code,
            'owner': room['owner'],
            'name': room['name'],
            'movie': room['movie'],
            'playing': room['playing'],
            'position': room['position'],
            'updated': room['updated'],
            'closed': bool(room['closed']),
            'members': members
        })


@app.post('/api/rooms/<code>/close')
def close_room(code):
    user, err = require_user()

    if err:
        return err

    with db_conn() as db:
        room = db.execute(
            'SELECT owner,closed FROM rooms WHERE code=?',
            (code,)
        ).fetchone()

        if not room:
            return fail('Комната не найдена', 404)

        if int(room['owner']) != int(user['id']):
            return fail('Завершить комнату может только её создатель', 403)

        if room['closed']:
            return jsonify({'closed': True})

        now = time.time()
        db.execute(
            '''
            UPDATE rooms
            SET closed=1,movie='',playing=0,position=0,updated=?
            WHERE code=?
            ''',
            (now, code)
        )

        event(
            db,
            code,
            user['id'],
            'room_closed',
            {'message': 'Комната завершена ведущим'}
        )

    return jsonify({'closed': True})


@app.post('/api/rooms/<code>/leave')
def leave_room(code):
    user, err = require_user()

    if err:
        return err

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail(
                'Ты не состоишь в комнате',
                403
            )

        db.execute(
            '''
            DELETE FROM members
            WHERE room=? AND user_id=?
            ''',
            (code, user['id'])
        )

        event(
            db,
            code,
            user['id'],
            'left',
            {'user_id': user['id']}
        )

        remaining = db.execute(
            '''
            SELECT COUNT(*) AS n
            FROM members
            WHERE room=?
            ''',
            (code,)
        ).fetchone()['n']

        if remaining == 0:
            db.execute(
                'DELETE FROM rooms WHERE code=?',
                (code,)
            )
        else:
            room = db.execute(
                'SELECT owner FROM rooms WHERE code=?', (code,)
            ).fetchone()
            if room and int(room['owner']) == int(user['id']):
                successor = db.execute(
                    'SELECT user_id FROM members WHERE room=? ORDER BY rowid LIMIT 1',
                    (code,)
                ).fetchone()
                if successor:
                    db.execute('UPDATE rooms SET owner=?,updated=? WHERE code=?',
                               (successor['user_id'], time.time(), code))
                    event(db, code, user['id'], 'owner_changed',
                          {'owner': successor['user_id']})

    return jsonify({'left': True})


# =====================================
# MOVIE AND PLAYBACK
# =====================================

@app.post('/api/rooms/<code>/movie')
def set_movie(code):
    user, err = require_user()

    if err:
        return err

    url = body().get('url', '')

    if not valid_url(url):
        return fail('Некорректная ссылка на фильм')

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)
        room = db.execute('SELECT owner FROM rooms WHERE code=?', (code,)).fetchone()
        if not room or int(room['owner']) != int(user['id']):
            return fail('Выбирать видео может только создатель комнаты', 403)

        db.execute(
            '''
            UPDATE rooms
            SET movie=?,
                playing=0,
                position=0,
                updated=?
            WHERE code=?
            ''',
            (
                url,
                time.time(),
                code
            )
        )

        event(
            db,
            code,
            user['id'],
            'movie',
            {'url': url}
        )

    return jsonify({'saved': True})


@app.post('/api/rooms/<code>/playback')
def playback(code):
    user, err = require_user()

    if err:
        return err

    data = body()

    try:
        position = float(
            data.get('position', 0)
        )

        if not math.isfinite(position):
            raise ValueError()

        position = max(
            0,
            min(position, 86400)
        )

    except (ValueError, TypeError):
        return fail(
            'Некорректная позиция видео'
        )

    playing = (
        1 if data.get('playing') else 0
    )

    now = time.time()

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)
        room = db.execute('SELECT owner FROM rooms WHERE code=?', (code,)).fetchone()
        if not room or int(room['owner']) != int(user['id']):
            return fail('Управлять воспроизведением может только создатель комнаты', 403)

        db.execute(
            '''
            UPDATE rooms
            SET playing=?,
                position=?,
                updated=?
            WHERE code=?
            ''',
            (
                playing,
                position,
                now,
                code
            )
        )

        event(
            db,
            code,
            user['id'],
            'playback',
            {
                'playing': playing,
                'position': position
            }
        )

    return jsonify({'saved': True})


# =====================================
# CHAT AND EVENTS
# =====================================

@app.post('/api/rooms/<code>/chat')
def chat(code):
    user, err = require_user()

    if err:
        return err

    message = str(
        body().get('message', '')
    ).strip()

    if not message or len(message) > 2000:
        return fail(
            'Сообщение пустое или слишком длинное'
        )

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)

        event(
            db,
            code,
            user['id'],
            'chat',
            {
                'name': user.get(
                    'first_name',
                    'Участник'
                ),
                'message': message
            }
        )

    return jsonify({'sent': True})


@app.get('/api/rooms/<code>/events')
def get_events(code):
    user, err = require_user()

    if err:
        return err

    try:
        since = max(
            0,
            int(request.args.get('since', 0))
        )
    except (ValueError, TypeError):
        return fail('Некорректный курсор')

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)

        rows = db.execute(
            '''
            SELECT id,user_id,type,data,created
            FROM events
            WHERE room=? AND id>?
            ORDER BY id ASC
            LIMIT 100
            ''',
            (code, since)
        ).fetchall()

        result = []

        for row in rows:
            try:
                payload = json.loads(row['data'])
            except Exception:
                payload = {}

            result.append({
                'id': row['id'],
                'user_id': row['user_id'],
                'type': row['type'],
                'data': payload,
                'created': row['created']
            })

    return jsonify(result)


@app.post('/api/rooms/<code>/reaction')
def room_reaction(code):
    user, err = require_user()
    if err:
        return err
    reaction = str(body().get('reaction', '')).strip()
    allowed = {'❤️', '😂', '🔥', '👏', '😮', '😢'}
    if reaction not in allowed:
        return fail('Неизвестная реакция')
    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)
        event(db, code, user['id'], 'reaction', {
            'name': user.get('first_name', 'Участник'),
            'reaction': reaction
        })
    return jsonify({'sent': True})


@app.get('/api/rooms/<code>/suggestions')
def room_suggestions(code):
    user, err = require_user()
    if err:
        return err

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)

        rows = db.execute(
            '''
            SELECT user_id,type,data,created
            FROM events
            WHERE room=? AND type IN ('suggestion','vote')
            ORDER BY id ASC
            ''',
            (code,)
        ).fetchall()

    suggestions = {}
    votes = {}
    for row in rows:
        try:
            data = json.loads(row['data'])
        except Exception:
            continue
        if row['type'] == 'suggestion':
            sid = str(data.get('id', ''))
            if sid:
                suggestions[sid] = {
                    'id': sid,
                    'title': str(data.get('title', ''))[:150],
                    'url': str(data.get('url', ''))[:1000],
                    'by': str(data.get('by', 'Участник'))[:80],
                    'created': row['created']
                }
        elif row['type'] == 'vote':
            sid = str(data.get('suggestion_id', ''))
            if sid in suggestions:
                votes.setdefault(sid, {})[int(row['user_id'])] = int(data.get('value', 0))

    result = []
    for sid, item in suggestions.items():
        current_votes = votes.get(sid, {})
        item['votes'] = sum(1 for value in current_votes.values() if value == 1)
        item['my_vote'] = current_votes.get(int(user['id']), 0)
        result.append(item)

    result.sort(key=lambda item: (item['votes'], item['created']), reverse=True)
    return jsonify(result[:50])


@app.post('/api/rooms/<code>/suggestions')
def add_room_suggestion(code):
    user, err = require_user()
    if err:
        return err

    data = body()
    title = str(data.get('title', '')).strip()[:150]
    url = str(data.get('url', '')).strip()[:1000]
    if not title:
        return fail('Укажи название фильма')
    if url and not valid_url(url):
        return fail('Ссылка должна начинаться с http:// или https://')

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)
        sid = uuid.uuid4().hex[:12]
        event(db, code, user['id'], 'suggestion', {
            'id': sid,
            'title': title,
            'url': url,
            'by': user.get('first_name', 'Участник')
        })
    return jsonify({'added': True, 'id': sid})


@app.post('/api/rooms/<code>/vote')
def vote_room_suggestion(code):
    user, err = require_user()
    if err:
        return err

    data = body()
    sid = str(data.get('suggestion_id', '')).strip()[:20]
    try:
        value = int(data.get('value', 1))
    except (TypeError, ValueError):
        return fail('Некорректный голос')
    if value not in (0, 1) or not sid:
        return fail('Некорректный голос')

    with db_conn() as db:
        if not member(db, code, user['id']):
            return fail('Нет доступа', 403)
        exists = db.execute(
            "SELECT 1 FROM events WHERE room=? AND type='suggestion' AND json_extract(data, '$.id')=? LIMIT 1",
            (code, sid)
        ).fetchone()
        if not exists:
            return fail('Предложение не найдено', 404)
        event(db, code, user['id'], 'vote', {
            'suggestion_id': sid,
            'value': value
        })
    return jsonify({'saved': True})


@app.post('/api/rooms/<code>/signal')
def room_signal(code):
    user, err = require_user()
    if err:
        return err
    data = body()
    try:
        target = int(data.get('to'))
    except (TypeError, ValueError):
        return fail('Не указан получатель сигнала')
    signal = data.get('signal')
    if not isinstance(signal, dict):
        return fail('Некорректный сигнал')
    encoded = json.dumps(signal, ensure_ascii=False)
    if len(encoded) > 24000:
        return fail('Слишком большой сигнал')
    with db_conn() as db:
        if not member(db, code, user['id']) or not member(db, code, target):
            return fail('Участник комнаты не найден', 403)
        event(db, code, user['id'], 'signal', {
            'to': target,
            'signal': signal
        })
    return jsonify({'sent': True})


# =====================================
# TELEGRAM BOT COMMANDS
# =====================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = update.effective_message

    if not message:
        return

    args = context.args or []

    if args and args[0].startswith('join_'):
        code = args[0][5:]
        await message.reply_text(
            f'🍿 Приглашение в комнату G4films: {code}',
            reply_markup=app_keyboard('join=' + code)
        )
        return

    await message.reply_text(
        '🎬 Добро пожаловать в G4films!\n'
        'Нажми кнопку ниже, чтобы открыть приложение.\n'
        '/room — комнаты\n'
        '/help — помощь',
        reply_markup=app_keyboard()
    )


async def room_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = update.effective_message

    if message:
        await message.reply_text(
            '🍿 Открывай комнаты, создавай новые и приглашай друзей.',
            reply_markup=app_keyboard('page=rooms')
        )


async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = update.effective_message

    if message:
        await message.reply_text(
            '🎬 G4films\n'
            '/start — открыть приложение\n'
            '/room — открыть комнаты\n'
            '/help — помощь',
            reply_markup=app_keyboard()
        )


# =====================================
# TELEGRAM WEBHOOK
# =====================================

BOT_APP = None
BOT_LOOP = None
BOT_READY = threading.Event()
TELEGRAM_WEBHOOK_URL = os.getenv(
    'TELEGRAM_WEBHOOK_URL',
    'https://g4films.onrender.com/telegram/webhook'
).strip()
# Derived from the bot token; never log or expose this value.
WEBHOOK_SECRET = hashlib.sha256(
    TOKEN.encode()
).hexdigest() if TOKEN else ''


@app.post('/telegram/webhook')
def telegram_webhook():
    if not BOT_READY.is_set() or BOT_APP is None or BOT_LOOP is None:
        return jsonify({'error': 'bot_not_ready'}), 503

    supplied_secret = request.headers.get(
        'X-Telegram-Bot-Api-Secret-Token',
        ''
    )
    if not WEBHOOK_SECRET or not hmac.compare_digest(
        supplied_secret,
        WEBHOOK_SECRET
    ):
        return jsonify({'error': 'unauthorized'}), 403

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'error': 'invalid_update'}), 400

    try:
        update = Update.de_json(payload, BOT_APP.bot)
        future = asyncio.run_coroutine_threadsafe(
            BOT_APP.process_update(update),
            BOT_LOOP
        )
        future.result(timeout=20)
        return '', 200
    except Exception:
        logging.exception('Telegram webhook update failed')
        return jsonify({'error': 'update_processing_failed'}), 500


# =====================================
# BOT THREAD
# =====================================

def run_bot():
    global BOT_APP, BOT_LOOP

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    BOT_LOOP = loop

    try:
        logging.info('Starting Telegram bot webhook...')

        bot = (
            Application.builder()
            .token(TOKEN)
            .build()
        )

        bot.add_handler(CommandHandler('start', start))
        bot.add_handler(CommandHandler('room', room_command))
        bot.add_handler(CommandHandler('help', help_command))

        loop.run_until_complete(bot.initialize())
        loop.run_until_complete(bot.start())
        loop.run_until_complete(
            bot.bot.set_webhook(
                url=TELEGRAM_WEBHOOK_URL,
                secret_token=WEBHOOK_SECRET,
                allowed_updates=Update.ALL_TYPES,
                drop_pending_updates=False
            )
        )

        BOT_APP = bot
        BOT_READY.set()
        logging.info('Telegram webhook registered successfully')
        loop.run_forever()

    except Exception:
        logging.exception('Telegram bot webhook stopped unexpectedly')
    finally:
        BOT_READY.clear()
        BOT_APP = None
        BOT_LOOP = None
        try:
            if loop.is_running():
                loop.stop()
            if not loop.is_closed():
                loop.close()
        except Exception:
            logging.exception('Telegram bot event loop cleanup failed')


# =====================================
# APPLICATION START
# =====================================

def main():
    if not TOKEN:
        raise RuntimeError(
            'BOT_TOKEN не задан в переменных Render'
        )

    logging.info('Initializing G4films...')

    init_db()

    logging.info('Starting Telegram bot thread...')

    bot_thread = threading.Thread(
        target=run_bot,
        name='telegram-bot',
        daemon=True
    )

    bot_thread.start()

    logging.info(
        'Telegram bot thread started'
    )

    logging.info(
        'Starting Flask on 0.0.0.0:%s',
        PORT
    )

    # Waitress is a production WSGI server; unlike Flask's dev server it
    # handles concurrent API requests reliably without spawning extra bot pollers.
    serve(
        app,
        host='0.0.0.0',
        port=PORT,
        threads=8,
        connection_limit=100,
        channel_timeout=30
    )


if __name__ == '__main__':
    main()

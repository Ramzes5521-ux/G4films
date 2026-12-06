
import os
import uuid
import logging
import threading

from flask import Flask
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = "G4filmsBot"

rooms = {}
user_rooms = {}

REACTIONS = ["❤️", "😂", "🔥", "😮"]

web = Flask(__name__)


@web.route("/")
def home():
    return "G4films API is running!"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if context.args and context.args[0].startswith("join_"):
        code = context.args[0][5:]

        if code in rooms:
            rooms[code]["users"].add(user.id)
            user_rooms[user.id] = code

            await update.message.reply_text(
                "🍿 Ты присоединился к комнате G4films!\n"
                "💬 Можешь общаться и отправлять реакции."
            )

            if rooms[code]["movie"]:
                await update.message.reply_text(
                    "🎬 Фильм в комнате:\n" + rooms[code]["movie"]
                )
            return

        await update.message.reply_text(
            "Комната не найдена или уже закрыта."
        )
        return

    await update.message.reply_text(
        "🎬 Добро пожаловать в G4films!\n\n"
        "/room — создать комнату\n"
        "/chat — общий чат\n"
        "/help — помощь"
    )


async def room(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    code = uuid.uuid4().hex[:8]

    rooms[code] = {
        "owner": user.id,
        "users": {user.id},
        "movie": None
    }

    user_rooms[user.id] = code

    link = f"https://t.me/{BOT_USERNAME}?start=join_{code}"

    await update.message.reply_text(
        "🍿 Комната G4films создана!\n\n"
        f"🔑 Код: {code}\n"
        f"🔗 Приглашение: {link}\n\n"
        "Отправь ссылку на фильм или сообщение для общего чата.\n"
        "Реакции: ❤️ 😂 🔥 😮"
    )


async def movie_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    code = user_rooms.get(user.id)

    if not code or code not in rooms:
        await update.message.reply_text(
            "Сначала создай комнату командой /room."
        )
        return

    message = update.message
    content = message.text.strip()

    if content.startswith(("https://", "http://")):
        rooms[code]["movie"] = content

        for member_id in rooms[code]["users"]:
            if member_id != user.id:
                try:
                    await context.bot.send_message(
                        chat_id=member_id,
                        text=f"🎬 Новый фильм в комнате G4films:\n{content}"
                    )
                except Exception:
                    logging.exception("Ошибка отправки фильма")

        await update.message.reply_text(
            "✅ Ссылка на фильм сохранена в комнате!\n\n"
            f"🎬 {content}"
        )
        return

    if content in REACTIONS:
        for member_id in rooms[code]["users"]:
            if member_id != user.id:
                try:
                    await context.bot.send_message(
                        chat_id=member_id,
                        text=f"{user.first_name} поставил реакцию {content}"
                    )
                except Exception:
                    logging.exception("Ошибка отправки реакции")

        await update.message.reply_text(
            f"✅ Реакция {content} отправлена участникам."
        )
        return

    for member_id in rooms[code]["users"]:
        if member_id != user.id:
            try:
                await context.bot.send_message(
                    chat_id=member_id,
                    text=f"💬 {user.first_name}:\n{content}"
                )
            except Exception:
                logging.exception("Ошибка отправки сообщения")

    await update.message.reply_text(
        "✅ Сообщение отправлено в чат комнаты."
    )


async def chat_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "💬 Общий чат G4films активен!\n\n"
        "Отправляй сообщения или реакции:\n"
        "❤️ 😂 🔥 😮"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🍿 G4films\n\n"
        "/start — запуск\n"
        "/room — создать комнату\n"
        "/chat — общий чат\n"
        "/help — помощь\n\n"
        "Отправляй ссылки, сообщения и реакции."
    )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("room", room))
    app.add_handler(CommandHandler("chat", chat_command))
    app.add_handler(CommandHandler("help", help_command))

    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, movie_link)
    )

    threading.Thread(
        target=lambda: web.run(
            host="0.0.0.0",
            port=int(os.environ.get("PORT", 8080)),
            debug=False,
            use_reloader=False
        ),
        daemon=True
    ).start()

    app.run_polling()


if __name__ == "__main__":
    main()

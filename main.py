
import os
import uuid
import logging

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


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if context.args and context.args[0].startswith("join_"):
        code = context.args[0][5:]

        if code in rooms:
            rooms[code]["users"].add(user.id)
            user_rooms[user.id] = code
            await update.message.reply_text(
                f"🍿 Ты присоединился к комнате G4films!\n"
                f"Код комнаты: {code}\n"
                "Теперь отправь ссылку на фильм."
            )
            return

        await update.message.reply_text("Комната не найдена или уже закрыта.")
        return

    await update.message.reply_text(
        "🎬 Добро пожаловать в G4films!\n\n"
        "/room — создать комнату\n"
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
        "Отправь ссылку на фильм, чтобы поделиться ею с друзьями."
    )


async def movie_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    code = user_rooms.get(user.id)

    if not code or code not in rooms:
        await update.message.reply_text(
            "Сначала создай комнату командой /room."
        )
        return

    movie_url = update.message.text.strip()

    if not movie_url.startswith(("https://", "http://")):
        await update.message.reply_text("Отправь корректную ссылку.")
        return

    rooms[code]["movie"] = movie_url

    for member_id in rooms[code]["users"]:
        if member_id != user.id:
            try:
                await context.bot.send_message(
                    chat_id=member_id,
                    text=f"🎬 Владелец комнаты поделился фильмом:\n{movie_url}"
                )
            except Exception:
                logging.exception("Не удалось отправить ссылку участнику")

    await update.message.reply_text(
        "✅ Ссылка на фильм сохранена в комнате!\n\n"
        f"🎬 {movie_url}\n\n"
        "Отправь её друзьям через приглашение в комнату."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🍿 G4films\n\n"
        "/start — запуск\n"
        "/room — создать комнату\n"
        "/help — помощь\n\n"
        "Отправь ссылку на видео после создания комнаты."
    )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("room", room))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, movie_link)
    )

    app.run_polling()


if __name__ == "__main__":
    main()




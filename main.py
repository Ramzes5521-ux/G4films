
import os
import uuid
import logging

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = "G4filmsBot"

rooms = {}

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if context.args and context.args[0].startswith("join_"):
        code = context.args[0][5:]

        if code in rooms:
            rooms[code]["users"].add(user.id)
            await update.message.reply_text(
                f"🍿 Ты присоединился к комнате G4films!\n"
                f"Код комнаты: {code}"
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

    link = f"https://t.me/{BOT_USERNAME}?start=join_{code}"

    await update.message.reply_text(
        "🎬 Комната G4films создана!\n\n"
        f"🔑 Код: {code}\n"
        f"🔗 Приглашение: {link}\n\n"
        "Отправь ссылку друзьям!"
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🍿 G4films\n\n"
        "/start — запуск\n"
        "/room — создать комнату\n"
        "/help — помощь"
    )

def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("room", room))
    app.add_handler(CommandHandler("help", help_command))

    app.run_polling()

if __name__ == "__main__":
    main()



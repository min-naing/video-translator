import asyncio
import logging
import sys
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, Request, Response
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters

from cooking_bot.config import TELEGRAM_TOKEN, WEBHOOK_URL
from cooking_bot.handlers import get_my_id, handle_message, start

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
    force=True,
)

# Prevent httpx/telegram from flooding Render logs (and exposing bot token in URLs)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

tg_app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
tg_app.add_handler(CommandHandler("start", start))
tg_app.add_handler(CommandHandler("id", get_my_id))
tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))


@asynccontextmanager
async def lifespan(app: FastAPI):
    await tg_app.initialize()
    await tg_app.start()
    if WEBHOOK_URL:
        webhook_endpoint = f"{WEBHOOK_URL}/webhook"
        await tg_app.bot.set_webhook(url=webhook_endpoint)
        logger.info("Telegram webhook registered at %s", webhook_endpoint)
    else:
        logger.info("Running without WEBHOOK_URL (local mode)")
    yield
    await tg_app.stop()
    await tg_app.shutdown()


api = FastAPI(lifespan=lifespan)


@api.get("/")
@api.head("/")
async def health_check():
    return {"status": "ok"}


@api.post("/webhook")
async def telegram_webhook(request: Request, background_tasks: BackgroundTasks):
    data = await request.json()
    update = Update.de_json(data, tg_app.bot)
    background_tasks.add_task(tg_app.process_update, update)
    return Response(status_code=200)


if __name__ == "__main__":
    logger.info("Starting bot locally in polling mode...")
    tg_app.run_polling()

import asyncio
import html
import logging
import re

from telegram import Message, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from cooking_bot.config import ALLOWED_USER_IDS
from cooking_bot.pipeline import process_cooking_video

logger = logging.getLogger(__name__)


def is_authorized(user_id: int | None) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    return user_id in ALLOWED_USER_IDS


async def get_my_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message and update.effective_user:
        await update.message.reply_text(
            f"Your Telegram ID: `{update.effective_user.id}`", parse_mode="Markdown"
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(
        "မင်္ဂလာပါ! Facebook ချက်ပြုတ်နည်း တရုတ် ဗီဒီယိုလင့်ခ် (Link) ပို့ပေးပါ။ မြန်မာလို ဘာသာပြန်ပေးပါမယ်။"
    )


def _split_cleanly(text: str, max_len: int) -> list[str]:
    """Splits text into chunks <= max_len, preferring newline or space boundaries."""
    chunks: list[str] = []
    remaining = text.strip()

    while len(remaining) > max_len:
        # Look for the last newline or space within the limit
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at == -1:
            split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            # Fallback for continuous Chinese text with no spaces/newlines
            split_at = max_len

        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()

    if remaining:
        chunks.append(remaining)
    return chunks


async def send_chunked_text(message: Message, header: str, text: str):
    """Sends a plain-text message in clean chunks under Telegram's 4096-character limit."""
    full_text = f"{header}\n\n{text}"
    for chunk in _split_cleanly(full_text, max_len=4000):
        await message.reply_text(chunk)


async def send_expandable_quote(message: Message, text: str):
    """Sends pure text inside collapsed Telegram expandable blockquotes safely under limits."""
    # Use 3000 raw chars so html.escape() + <blockquote expandable> never exceeds 4096 chars
    for chunk in _split_cleanly(text, max_len=3000):
        escaped = html.escape(chunk)
        await message.reply_text(
            f"<blockquote expandable>{escaped}</blockquote>",
            parse_mode=ParseMode.HTML,
        )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user_id = update.effective_user.id if update.effective_user else None
    if not is_authorized(user_id):
        logger.warning("Unauthorized access attempt by Telegram user ID: %s", user_id)
        await update.message.reply_text(
            "⛔ တောင်းပန်ပါတယ်၊ သင့်အကောင့်ကို ဤ Bot တွင် အသုံးပြုခွင့် ပေးမထားပါ။\n\n"
            "အသုံးပြုခွင့် တောင်းခံရန် အောက်ပါ သင်၏ User ID ကို နှိပ်၍ Copy ကူးပြီး ပို့ပေးပါ 👇"
        )
        if user_id is not None:
            await update.message.reply_text(
                f"<code>{user_id}</code>",
                parse_mode=ParseMode.HTML,
            )
        return

    urls = re.findall(r"(https?://\S+)", update.message.text)
    if not urls:
        await update.message.reply_text("Facebook ဗီဒီယို လင့်ခ်လေး ပို့ပေးပါနော်။")
        return

    status_msg = await update.message.reply_text(
        "ဗီဒီယိုကို နားထောင်ပြီး ဘာသာပြန်နေပါတယ်... ခဏစောင့်ပါနော် 🍳"
    )

    try:
        zh_text, burmese_recipe = await asyncio.to_thread(
            process_cooking_video, urls[0], update.effective_chat.id
        )
        await send_expandable_quote(update.message, zh_text)
        if burmese_recipe:
            await send_chunked_text(
                update.message, "🇲🇲 မြန်မာဘာသာပြန် (Burmese):", burmese_recipe
            )
        else:
            await update.message.reply_text(
                "⚠️ ယနေ့အတွက် ဘာသာပြန်စနစ် ပြည့်သွားပါပြီ။ အပေါ်က တရုတ်စာသားကို Copy ကူးပြီး ChatGPT သို့မဟုတ် Gemini တွင် ထည့်၍ ဘာသာပြန်နိုင်ပါသည်နော်။"
            )
        await status_msg.delete()
    except ValueError as e:
        # Clean user-facing Burmese message (e.g. silent video with no spoken audio)
        await status_msg.edit_text(str(e))
    except Exception:
        logger.exception("Failed to process video URL %s", urls[0])
        await status_msg.edit_text(
            "ဗီဒီယိုကို ဘာသာပြန်ရာတွင် အခက်အခဲရှိနေပါသည်။ ခဏနေမှ ထပ်စမ်းကြည့်ပေးပါနော်။"
        )

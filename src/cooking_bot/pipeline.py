import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import imageio_ffmpeg
import yt_dlp
from google import genai
from google.genai.errors import APIError as GenAPIError
from google.genai.errors import ServerError as GenServerError
from groq import APIError as GroqAPIError
from groq import Groq, RateLimitError

from cooking_bot.config import GEMINI_API_KEY, GROQ_API_KEY

logger = logging.getLogger(__name__)

groq_client = Groq(api_key=GROQ_API_KEY)
gemini_client = genai.Client(api_key=GEMINI_API_KEY)

WHISPER_MODELS = ["whisper-large-v3", "whisper-large-v3-turbo"]
GEMINI_MODELS = [
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
]

MAX_CACHE_SIZE = 100
CACHE_TTL_SECONDS = 10 * 60  # 10 minutes

# Stores: cache_key -> (expires_at_timestamp, zh_text, burmese_text)
_result_cache: OrderedDict[str, tuple[float, str, str]] = OrderedDict()
_cache_lock = threading.Lock()


def normalize_fb_url(raw_url: str) -> str:
    """Strips Facebook share tracking params while preserving video IDs."""
    parsed = urlparse(raw_url.strip())
    # Keep only essential query params (like ?v=12345 on https://facebook.com)
    allowed_params = {"v", "story_fbid", "id"}
    query = parse_qs(parsed.query)
    clean_query = {k: v[0] for k, v in query.items() if k in allowed_params}
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
            "",
            urlencode(clean_query),
            "",
        )
    )


def get_writable_cookie_path(unique_id: str) -> str | None:
    """Copies cookies.txt to a writable temp file so Render's read-only secret mount works."""
    for candidate in ("/etc/secrets/cookies.txt", "cookies.txt"):
        if os.path.exists(candidate):
            temp_cookie = os.path.join(
                tempfile.gettempdir(), f"fb_cookies_{unique_id}.txt"
            )
            shutil.copyfile(candidate, temp_cookie)
            return temp_cookie
    return None


def download_audio(fb_url: str, unique_id: int) -> tuple[str, str | None]:
    temp_dir = tempfile.gettempdir()
    base_path = os.path.join(temp_dir, f"audio_{unique_id}")
    mp3_path = f"{base_path}.mp3"
    cookie_path = get_writable_cookie_path(unique_id)

    ydl_opts = {
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "format": "bestaudio/best",
        "outtmpl": f"{base_path}.%(ext)s",
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "64",
            }
        ],
        "postprocessor_args": ["-ac", "1", "-ar", "16000"],
        "quiet": True,
    }

    if cookie_path:
        ydl_opts["cookiefile"] = cookie_path

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([fb_url])

    return mp3_path, cookie_path


def transcribe_chinese(audio_path: str) -> str:
    with open(audio_path, "rb") as file:
        audio_bytes = file.read()

    filename = os.path.basename(audio_path)
    last_error: Exception | None = None
    for model_name in WHISPER_MODELS:
        try:
            transcription = groq_client.audio.transcriptions.create(
                file=(filename, audio_bytes),
                model=model_name,
                language="zh",
                temperature=0,
                # prompt="中餐烹饪教学：生抽、老抽、料酒、蚝油、淀粉、葱姜蒜、焯水、翻炒、大火收汁。",
            )
            return transcription.text

        except (RateLimitError, GroqAPIError) as e:
            logger.warning(
                "Groq model %s failed (%s), trying fallback...", model_name, e
            )
            last_error = e

    raise RuntimeError(f"All Groq Whisper models failed: {last_error}")


def translate_to_burmese(zh_text: str) -> str:
    prompt = f"""Translate this Chinese cooking video transcript into clear, natural Burmese (Unicode) for an aunt who loves cooking.
- Format cleanly with:
  1) ပါဝင်ပစ္စည်းများ (Ingredients list if mentioned)
  2) ချက်ပြုတ်နည်း အဆင့်ဆင့် (Step-by-step instructions)
- Fix minor speech-to-text homophone errors using cooking context.
- Use natural Burmese cooking terms (e.g., 生抽 = ပဲငံပြာရည်အကြည်, 老抽 = ပဲငံပြာရည်အနောက်, 蚝油 = ခရုဆီ, 淀粉 = ကော်မှုန့်, 焯水 = ရေနွေးဖျောသည်).

Chinese Transcript:
{zh_text}"""

    last_error: Exception | None = None

    for model_name in GEMINI_MODELS:
        try:
            response = gemini_client.models.generate_content(
                model=model_name,
                contents=prompt,
            )
            if response.text:
                return response.text
        except GenServerError as e:
            logger.warning(
                "Gemini %s temporarily unavailable (%s), trying fallback...",
                model_name,
                e.code,
            )
            last_error = e
        except GenAPIError as e:
            logger.warning(
                "Gemini %s API error (%s), trying fallback...", model_name, e.code
            )
            last_error = e

    raise RuntimeError(f"All Gemini models failed: {last_error}")


def process_cooking_video(fb_url: str, chat_id: int) -> tuple[str, str | None]:
    """End-to-end pipeline with in-memory LRU caching for duplicate video links."""
    cache_key = normalize_fb_url(fb_url)
    now = time.monotonic()

    with _cache_lock:
        if cache_key in _result_cache:
            expires_at, zh_text, burmese_text = _result_cache[cache_key]
            if now < expires_at:
                _result_cache.move_to_end(cache_key)
                logger.info("Cache hit for URL: %s", cache_key)
                return _result_cache[cache_key]
            else:
                # Expired after 15 minutes — remove it so it refreshes
                del _result_cache[cache_key]

    unique_id = f"{chat_id}_{uuid.uuid4().hex[:8]}"
    audio_path: str | None = None
    cookie_path: str | None = None

    try:
        audio_path, cookie_path = download_audio(fb_url, unique_id)

        zh_text = transcribe_chinese(audio_path)
        if not zh_text.strip():
            raise ValueError("ဗီဒီယိုထဲတွင် စကားပြောသံ မတွေ့ရပါ (စာတန်းထိုးသီးသန့် ဗီဒီယို ဖြစ်နိုင်ပါသည်)။")
        try:
            burmese_text = translate_to_burmese(zh_text)
        except RuntimeError:
            logger.exception("All Gemini models failed; returning transcript only.")
            burmese_text = None

        # Only cache complete results (when both transcript & Burmese translation succeeded)
        if burmese_text:
            with _cache_lock:
                _result_cache[cache_key] = (
                    time.monotonic() + CACHE_TTL_SECONDS,
                    zh_text,
                    burmese_text,
                )
                if len(_result_cache) > MAX_CACHE_SIZE:
                    _result_cache.popitem(last=False)

        return zh_text, burmese_text
    finally:
        for path in (audio_path, cookie_path):
            if path and os.path.exists(path):
                os.remove(audio_path)

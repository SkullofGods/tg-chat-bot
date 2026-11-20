"""Короткие реплики Сглыпы через провайдеров с бесплатными квотами."""

import asyncio
import logging
import time

import aiohttp

from config import CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN, GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Ты Сглыпа, завсегдатай дружеского чата. Ответь по-русски на последнее сообщение "
    "одной-двумя короткими фразами, как в переписке. Если задали вопрос, сначала ответь "
    "по делу. Для шутки обыграй конкретную деталь или подхвати шутку собеседника. "
    "Местные мемы — Толян и казино «Золотой казан», вспоминай их только к месту. "
    "Пиши без подписи и разметки. Если прислали только тип вложения, не выдумывай его содержимое."
)


_providers = [
    ("Groq", GROQ_API_KEY, "https://api.groq.com/openai/v1/chat/completions",
     {"model": "openai/gpt-oss-20b", "reasoning_effort": "low", "max_completion_tokens": 512}),
    ("Gemini", GEMINI_API_KEY, "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
     {"model": "gemini-3.1-flash-lite", "max_tokens": 256}),
    ("Cloudflare", CLOUDFLARE_API_TOKEN if CLOUDFLARE_ACCOUNT_ID else "",
     f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/chat/completions",
     {"model": "@cf/google/gemma-4-26b-a4b-it", "max_completion_tokens": 256, "options": {"rejectIfBusy": True}}),
    ("OpenRouter", OPENROUTER_API_KEY, "https://openrouter.ai/api/v1/chat/completions",
     {"model": "openrouter/free", "max_tokens": 256}),
]
_configured = [provider for provider in _providers if provider[1]]
_retry_at: dict[str, float] = {}


def enabled() -> bool:
    return bool(_configured)


async def generate_reply(text: str, previous_reply: str = "") -> str | None:
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if previous_reply:
        messages.append({"role": "assistant", "content": previous_reply[:1000]})
    messages.append({"role": "user", "content": text[:3000]})
    providers = [provider for provider in _configured if _retry_at.get(provider[0], 0) <= time.monotonic()]
    if not providers:
        return None
    timeout = aiohttp.ClientTimeout(total=6 if len(providers) > 1 else 12, ceil_threshold=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for name, key, url, params in providers:
            try:
                async with session.post(url, headers={"Authorization": f"Bearer {key}"},
                                        json={**params, "messages": messages}) as response:
                    response.raise_for_status()
                    data = await response.json()
                content = data["choices"][0]["message"]["content"]
                if isinstance(content, str) and content.strip():
                    return content.strip()[:1000]
                logger.warning("%s вернул пустую реплику", name)
            except aiohttp.ClientResponseError as exc:
                if exc.status == 429:
                    retry = (exc.headers or {}).get("Retry-After", "")
                    delay = int(retry) if retry.isascii() and retry.isdigit() and len(retry) <= 6 else 60
                    _retry_at[name] = time.monotonic() + max(1, delay)
                logger.warning("%s не смог ответить (HTTP %s)", name, exc.status)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
                logger.warning("Не удалось получить реплику %s (%s)", name, type(exc).__name__)
    return None

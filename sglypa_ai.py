"""Короткие реплики Сглыпы через Groq Free и OpenRouter."""

import asyncio
import logging

import aiohttp

from config import GROQ_API_KEY, OPENROUTER_API_KEY

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Ты Сглыпа, завсегдатай дружеского чата. Ответь по-русски на последнее сообщение "
    "одной-двумя короткими фразами, как в переписке. Если задали вопрос, сначала ответь "
    "по делу. Для шутки обыграй конкретную деталь или подхвати шутку собеседника. "
    "Местные мемы — Толян и казино «Золотой казан», вспоминай их только к месту. "
    "Пиши без подписи и разметки. Если прислали только тип вложения, не выдумывай его содержимое."
)


def enabled() -> bool:
    return bool(GROQ_API_KEY or OPENROUTER_API_KEY)


async def generate_reply(text: str, previous_reply: str = "") -> str | None:
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if previous_reply:
        messages.append({"role": "assistant", "content": previous_reply[:1000]})
    messages.append({"role": "user", "content": text[:3000]})
    providers = (
        ("Groq", GROQ_API_KEY, "https://api.groq.com/openai/v1/chat/completions",
         {"model": "openai/gpt-oss-20b", "reasoning_effort": "low", "max_completion_tokens": 512}),
        ("OpenRouter", OPENROUTER_API_KEY, "https://openrouter.ai/api/v1/chat/completions",
         {"model": "openrouter/free", "max_tokens": 256}),
    )
    timeout = aiohttp.ClientTimeout(total=6 if GROQ_API_KEY and OPENROUTER_API_KEY else 12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for name, key, url, params in providers:
            if not key:
                continue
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
                logger.warning("%s не смог ответить (HTTP %s)", name, exc.status)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
                logger.warning("Не удалось получить реплику %s (%s)", name, type(exc).__name__)
    return None

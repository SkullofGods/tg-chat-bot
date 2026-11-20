"""Короткие реплики Сглыпы через бесплатные модели OpenRouter."""

import asyncio
import logging

import aiohttp

from config import OPENROUTER_API_KEY

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Ты Сглыпа, завсегдатай дружеского чата. Ответь по-русски на последнее сообщение "
    "одной-двумя короткими фразами, как в переписке. Если задали вопрос, сначала ответь "
    "по делу. Для шутки обыграй конкретную деталь или подхвати шутку собеседника. "
    "Местные мемы — Толян и казино «Золотой казан», вспоминай их только к месту. "
    "Пиши без подписи и разметки. Если прислали только тип вложения, не выдумывай его содержимое."
)


async def generate_reply(text: str, previous_reply: str = "") -> str | None:
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if previous_reply:
        messages.append({"role": "assistant", "content": previous_reply[:1000]})
    messages.append({"role": "user", "content": text[:3000]})
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
            async with session.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"},
                json={"model": "openrouter/free", "messages": messages, "max_tokens": 256},
            ) as response:
                response.raise_for_status()
                data = await response.json()
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, str) and content.strip():
            return content.strip()[:1000]
        logger.warning("OpenRouter вернул пустую реплику")
    except aiohttp.ClientResponseError as exc:
        logger.warning("OpenRouter не смог ответить (HTTP %s)", exc.status)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("Не удалось получить реплику OpenRouter (%s)", type(exc).__name__)
    return None

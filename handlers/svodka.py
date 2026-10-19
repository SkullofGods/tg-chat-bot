"""/svodka [часы] — о чём говорили в беседе. В личке — сводка главной беседы, если ты в ней состоишь."""

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

import limits
import members
import svodka
import texts
from loader import db

router = Router(name="svodka")

COOLDOWN_SECONDS = 2 * 60


@router.message(Command("svodka", "сводка"))
async def cmd_svodka(message: Message, command: CommandObject):
    user = message.from_user
    if not user:
        return
    hours = svodka.parse_hours(command.args)
    if hours is None:
        await message.reply(texts.SVODKA_HELP.format(max_hours=svodka.KEEP_HOURS))
        return

    if members.is_group(message.chat):
        chat_id, username = message.chat.id, message.chat.username
    else:
        chat_id, username = db.get_main_chat(), None
        if not chat_id or await members.check_member(chat_id, user.id) is not True:
            await message.reply(texts.SVODKA_NOT_MEMBER)
            return

    if not await limits.allow(message, "svodka", COOLDOWN_SECONDS):
        return
    limits.mark(message.chat.id, user.id, "svodka")
    await message.reply(await svodka.build(chat_id, hours, username))

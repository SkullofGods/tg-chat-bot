from aiogram import Router

from . import (
    casino, chat, countdown, debug, donations, family, fun, profile, service, shop, stats, svodka, tajik_day,
)


def build_router() -> Router:
    router = Router(name="root")
    # Порядок важен: chat ловит все остальные сообщения, поэтому он последний
    router.include_routers(
        debug.router,
        countdown.router,
        donations.router,
        service.router,
        profile.router,
        family.router,
        fun.router,
        casino.router,
        shop.router,
        tajik_day.router,
        stats.router,
        svodka.router,
        chat.router,
    )
    return router

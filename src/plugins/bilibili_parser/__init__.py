from nonebot import get_plugin_config, on_message, require
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq import Event as QQEvent
from nonebot.log import logger
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

from .config import Config
from .extractor import collect_event_payload, discover_resources

require("nonebot_plugin_htmlkit")

from .service import BilibiliService

__plugin_meta__ = PluginMetadata(
    name="Bilibili 自动解析",
    description="静默识别并解析 Bilibili 视频、专栏、动态和直播内容",
    usage="无需指令，直接发送 Bilibili 链接、BV/AV/CV 号或分享卡片",
    config=Config,
)

plugin_config = get_plugin_config(Config)


async def _bilibili_rule(bot: Bot, event: Event) -> bool:
    if not isinstance(bot, QQBot):
        return False
    return bool(discover_resources(collect_event_payload(event)))


bilibili_parser = on_message(
    rule=Rule(_bilibili_rule),
    priority=10,
    block=False,
)


@bilibili_parser.handle()
async def handle_bilibili(bot: QQBot, event: QQEvent) -> None:
    references = discover_resources(collect_event_payload(event))
    if not references:
        return

    service = BilibiliService(plugin_config)
    try:
        await service.handle(bot, event, references)
    except Exception:  # noqa: BLE001 - matcher boundary must not break other plugins
        logger.exception("Bilibili parser failed unexpectedly")
        await bilibili_parser.send("B站内容解析失败，稍后再试")

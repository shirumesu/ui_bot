from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq import Event as QQEvent
from nonebot.adapters.qq import MessageSegment
from nonebot.adapters.qq.event import QQMessageEvent
from nonebot.log import logger

from .client import BilibiliClient, BilibiliError
from .config import Config
from .models import ParsedResource, ResourceKind, ResourceRef
from .renderer import build_fallback_text, render_resource_card


class BilibiliService:
    def __init__(self, config: Config) -> None:
        self.config = config

    async def handle(
        self,
        bot: QQBot,
        event: QQEvent,
        references: list[ResourceRef],
    ) -> None:
        limit = max(self.config.bilibili_parser_max_resources, 1)
        selected = references[:limit]
        resolved_seen: set[tuple[ResourceKind, str]] = set()

        async with BilibiliClient(self.config) as client:
            for ref in selected:
                try:
                    resolved = await client.resolve(ref)
                    if resolved.identity in resolved_seen:
                        continue
                    resolved_seen.add(resolved.identity)
                    resource = await client.fetch(resolved)
                    await self._send_card(bot, event, resource, client)
                    if resource.ref.kind is ResourceKind.VIDEO:
                        await self._send_video(bot, event, resource, client)
                except BilibiliError as error:
                    logger.warning(
                        "Failed to parse Bilibili resource {}: {}",
                        ref.url,
                        error,
                    )
                    await bot.send(event, f"B站内容解析失败：{error}")

        if len(references) > limit:
            await bot.send(
                event,
                f"本条消息识别到 {len(references)} 个 B站内容，"
                f"为避免刷屏仅解析前 {limit} 个",
            )

    async def _send_card(
        self,
        bot: QQBot,
        event: QQEvent,
        resource: ParsedResource,
        client: BilibiliClient,
    ) -> None:
        try:
            image = await render_resource_card(resource, client, self.config)
            await bot.send(
                event,
                MessageSegment.file_image(
                    image,
                    file_name=f"bilibili_{resource.ref.resource_id}.jpg",
                ),
            )
        except Exception:  # noqa: BLE001 - rendering has a required text fallback
            logger.exception("Failed to render Bilibili card")
            await bot.send(event, build_fallback_text(resource))

    async def _send_video(
        self,
        bot: QQBot,
        event: QQEvent,
        resource: ParsedResource,
        client: BilibiliClient,
    ) -> None:
        if not isinstance(event, QQMessageEvent):
            await bot.send(
                event,
                f"当前 QQ 频道消息不支持本地视频上传，可前往观看："
                f"{resource.canonical_url}",
            )
            return
        try:
            decision = await client.download_video(resource)
        except BilibiliError as error:
            logger.warning("Failed to download Bilibili video: {}", error)
            await bot.send(event, f"{error}，可前往原链接观看")
            return
        if decision.notice:
            await bot.send(event, decision.notice)
            return
        if decision.media:
            await bot.send(
                event,
                MessageSegment.file_video(
                    decision.media.data,
                    file_name=decision.media.file_name,
                ),
            )

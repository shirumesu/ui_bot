import base64
from dataclasses import dataclass
from pathlib import Path

from nonebot_plugin_htmlkit import template_to_pic

from .client import BilibiliClient
from .config import Config
from .models import ParsedResource

TEMPLATE_DIR = Path(__file__).parent / "templates"


@dataclass(frozen=True, slots=True)
class RenderBlock:
    kind: str
    value: str


def _as_data_uri(data: bytes, content_type: str) -> str:
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{content_type};base64,{encoded}"


async def render_resource_card(  # noqa: C901 - enforces two independent budgets
    resource: ParsedResource,
    client: BilibiliClient,
    config: Config,
) -> bytes:
    max_chars = max(config.bilibili_parser_render_max_chars, 200)
    max_images = max(config.bilibili_parser_render_max_images, 1)
    max_image_bytes = max(config.bilibili_parser_image_max_bytes, 1)
    total_image_limit = max(config.bilibili_parser_image_total_max_bytes, 1)

    wanted_urls: list[str] = []
    for url in [resource.cover_url, *resource.image_urls]:
        if url and url not in wanted_urls:
            wanted_urls.append(url)

    image_data: dict[str, str] = {}
    downloaded_total = 0
    for url in wanted_urls[:max_images]:
        remaining = total_image_limit - downloaded_total
        if remaining <= 0:
            break
        downloaded = await client.download_image(
            url,
            min(max_image_bytes, remaining),
        )
        if downloaded is None:
            continue
        data, content_type = downloaded
        downloaded_total += len(data)
        image_data[url] = _as_data_uri(data, content_type)

    blocks: list[RenderBlock] = []
    consumed_chars = 0
    included_images: set[str] = set()
    text_truncated = False
    for block in resource.blocks:
        if block.kind == "image":
            if block.value in image_data:
                blocks.append(RenderBlock("image", image_data[block.value]))
                included_images.add(block.value)
            continue

        remaining = max_chars - consumed_chars
        if remaining <= 0:
            text_truncated = True
            break
        value = block.value
        if len(value) > remaining:
            value = f"{value[:remaining].rstrip()}…"
            text_truncated = True
        blocks.append(RenderBlock(block.kind, value))
        consumed_chars += len(value)

    cover = image_data.get(resource.cover_url, "")
    if not blocks and resource.description:
        description = resource.description[:max_chars]
        text_truncated = len(resource.description) > max_chars
        blocks.append(RenderBlock("text", description))

    omitted_images = max(len(wanted_urls) - len(image_data), 0)
    return await template_to_pic(
        template_path=TEMPLATE_DIR,
        template_name="card.html",
        templates={
            "resource": resource,
            "blocks": blocks,
            "cover": cover,
            "included_images": included_images,
            "text_truncated": text_truncated,
            "omitted_images": omitted_images,
        },
        dpi=110,
        max_width=900,
        device_height=10,
        allow_refit=False,
        image_format="jpeg",
        jpeg_quality=86,
    )


def build_fallback_text(resource: ParsedResource) -> str:
    lines = [
        f"【B站{resource.ref.kind.label}】{resource.title}",
        f"UP主：{resource.author or '未知'}",
    ]
    if resource.published_at:
        lines.append(f"发布：{resource.published_at}")
    if resource.stats:
        lines.append("　".join(f"{label} {value}" for label, value in resource.stats))
    if resource.description:
        description = resource.description.replace("\n\n", "\n")
        lines.extend(("", description[:500]))
    if resource.comments:
        lines.extend(("", "【热门评论】"))
        for index, comment in enumerate(resource.comments, 1):
            likes = f"  👍 {comment.likes}" if comment.likes else ""
            lines.append(f"{index}. {comment.author}{likes}")
            lines.append(comment.message)
            for reply in comment.replies:
                reply_likes = f"  👍 {reply.likes}" if reply.likes else ""
                lines.append(f"   └ {reply.author}{reply_likes}：{reply.message}")
    lines.extend(("", resource.canonical_url))
    return "\n".join(lines)

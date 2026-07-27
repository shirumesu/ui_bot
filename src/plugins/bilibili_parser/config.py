from pydantic import BaseModel


class Config(BaseModel):
    bilibili_parser_max_resources: int = 3
    bilibili_parser_render_max_chars: int = 8000
    bilibili_parser_render_max_images: int = 9
    bilibili_parser_hot_comments: int = 3
    bilibili_parser_comment_replies: int = 2
    bilibili_parser_image_max_bytes: int = 8 * 1024 * 1024
    bilibili_parser_image_total_max_bytes: int = 24 * 1024 * 1024
    bilibili_parser_video_max_duration: int = 5 * 60
    bilibili_parser_video_max_bytes: int = 20 * 1024 * 1024

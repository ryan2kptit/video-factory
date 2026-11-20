"""MẪU plugin video (khung, chưa nối API thật). Sao chép thành plugins/<ten>.py rồi điền phần TODO.

Tên file bắt đầu bằng "_" nên factory bỏ qua file mẫu này. File mới (ví dụ plugins/kling.py) sẽ được nạp tự động.
Dùng trong pack: "video": {"provider": "kling", "model": "...", "resolution": "720p"}.

Quy tắc:
- Đọc key từ os.environ (điền trong .env, ví dụ KLING_API_KEY=). Không in key ra màn hình, không ghi vào file.
- Trước mỗi lần gọi trả tiền khác video: self.ctx.guard.check("<việc gì>", est_usd). (Video: khâu clips đã tự kiểm
  ngân sách bằng estimate() trước khi gọi start().)
- Ghi chi phí thật: self.ctx.ledger.add("video", model, cost_usd, "api" | "estimate", seconds=..., tag=tag).
- start() trả job id ngay; wait() chờ tới khi xong; download() tải file về đúng đường dẫn dest.
- Chạy `vf providers` để thấy plugin, rồi `pytest tests/test_providers_contract.py`.
"""
from __future__ import annotations

import os
from pathlib import Path

from vfactory.providers.base import VideoProvider
from vfactory.providers.registry import register

PRICE_PER_SECOND = {"model-mau": 0.05}  # TODO: bảng giá thật, USD mỗi giây video


@register("video", "mau")
class MauVideo(VideoProvider):
    info = {"durations": [5, 10], "modes": ["i2v"], "resolutions": ["720p", "1080p"]}

    def estimate(self, seconds: float = 0, model: str = "model-mau", **kw) -> float:
        return seconds * PRICE_PER_SECOND.get(model, 0.05)

    def _key(self) -> str:
        key = os.environ.get("MAU_API_KEY", "").strip()
        if not key:
            raise SystemExit("Thiếu MAU_API_KEY trong .env")
        return key

    def start(self, prompt, *, image, duration, resolution, aspect_ratio, model, reference_images=None) -> str:
        raise NotImplementedError("TODO: gửi ảnh + prompt lên API, trả về job id")

    def wait(self, job_id, *, tag, model) -> dict:
        raise NotImplementedError("TODO: hỏi trạng thái tới khi xong; ghi ledger; trả {'url': ..., 'seconds': ...}")

    def download(self, result, dest: Path) -> Path:
        raise NotImplementedError("TODO: tải result['url'] về dest (không gửi kèm key)")

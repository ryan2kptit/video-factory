# Video Factory

Factory biến **một file tập** (lời đọc + bảng shot) cộng **một channel pack** (bible của kênh) thành video dọc 1080×1920, rồi đăng TikTok sau khi bạn bấm duyệt.

Factory được đóng gói từ pipeline Phòng 302 (`~/Documents/phong302-pipeline`). Pipeline đó vẫn chạy như cũ; factory không sửa gì bên đó.

```
file tập ─► script ─► giọng ─► timeline ─► ảnh ─► clip ─► dựng ─► gói đăng ─► Duyệt & đăng ─► TikTok
            [cổng 1]                       [cổng 2]                            [cổng 3 + đồng ý đăng]
```

- **Channel pack** (`packs/<kênh>/`): style tokens, nhân vật, giọng, màu và font, thẻ, luật ngôn ngữ, luật phụ đề, lịch và nhãn khi đăng, trần chi phí.
- **Plugin** theo năng lực: `tts`, `convert` (đổi giọng), `image`, `video`, `vision` (chấm ảnh, kiểm clip), `stt`, `llm`, `publish`. Đổi nhà cung cấp chỉ cần đổi một dòng trong pack.
- Thiết kế đầy đủ: [docs/DESIGN.md](docs/DESIGN.md).

## Cài một lần

```bash
cd ~/Documents/video-factory
python3 -m venv .venv && .venv/bin/pip install -e ".[test]"
brew install ffmpeg          # nếu máy chưa có
cp .env.example .env         # rồi tự điền key vào .env, không dán key vào chat
```

Thêm `.venv/bin` vào PATH, hoặc gõ `.venv/bin/vf` thay cho `vf`.

## Làm một tập

```bash
vf validate packs/phong302/episodes/tap-06.json        # kiểm miễn phí
vf run packs/phong302/episodes/tap-06.json --mock      # chạy thử miễn phí, ra MP4 giả
vf run packs/phong302/episodes/tap-06.json             # chạy thật, dừng ở từng cổng
vf run packs/phong302/episodes/tap-06.json --approve script
vf run packs/phong302/episodes/tap-06.json --approve images
vf review packs/phong302/episodes/tap-06.json          # trang Duyệt & đăng
```

| Cổng | Xem gì | Duyệt |
|---|---|---|
| script | `runs/<kênh>/<tập>/review/script.md`: lời, shot, cảnh báo, **chi phí ước tính**. Chưa tốn tiền. | `--approve script` |
| images | `review/images.jpg`. Muốn chọn ảnh khác: `runs/<kênh>/<tập>/overrides.json` = `{"picks": {"07": 1}}` | `--approve images` |
| final | Trang **Duyệt & đăng** (`vf review`); hoặc xem `out/<tập>.mp4` rồi `--approve final` để chỉ duyệt, chưa đăng | nút trên trang |

- **Duyệt cổng script nghĩa là đồng ý mức chi phí ước tính.** Pack còn có trần chi phí mỗi tập (`budget.max_usd`, `budget.max_credits`). Trước mỗi lần gọi API trả tiền, factory cộng số đã tiêu với số ước tính; vượt trần thì dừng và không gửi gì. Muốn đặt trần riêng cho một lần chạy thì thêm `--max-usd 3`.
- Sửa kịch bản sau khi đã duyệt: factory báo "đã đổi sau khi duyệt" nhưng không chặn. Muốn chặn hẳn, đặt `gates.strict: true` trong pack. Riêng cổng final luôn gắn với đúng file video: dựng lại ra file mới thì phải duyệt lại.
- `vf status <tập>`: các cổng, chi phí, trạng thái đăng. `vf cost <kênh>`: chi phí cả kênh.

### Không trả tiền hai lần

- Mọi file sinh ra được lưu theo hash của đầu vào (lời, prompt, ảnh tham chiếu, model, plugin) trong `runs/<kênh>/<tập>/work/`. Chạy lại thì bước nào đã có file sẽ bỏ qua; sửa một prompt thì chỉ shot đó làm lại.
- Lệnh tạo video lưu job id trước khi chờ, nên bị ngắt giữa chừng thì lần sau chờ tiếp đúng job đó.
- Clip của cùng ảnh và cùng prompt đã có ở độ dài khác thì được dùng lại: làm chậm tối đa 15%, rồi giữ khung cuối.
- Factory từ chối file tập có dấu chấm trong tên (bản sao như `tap-01.v3.json` sẽ mua lại mọi thứ).
- Các nút của từng đoạn lời và từng shot giữ nguyên như pipeline cũ:
  - đoạn lời: `take`, `keep_audio`, `convert_render` (tên cũ `sts_render`), `convert` (tên cũ `sts`);
  - shot: `image_variant`, `image_fix`, `animate: "still"`, `reuse`, `source_clip`, `montage`, `tags`, `popups`.

### Mock và giọng có sẵn

- `--mock`: mọi plugin chạy giả, không cần key, không tốn tiền. Giọng là "Linh" của macOS, ảnh là khung màu, clip là ảnh zoom chậm, bước đăng ghi ra request lẽ ra sẽ gửi. Kết quả nằm ở `runs/<kênh>/<tập>__mock/`.
- `--voice-replay <thư mục>`: dùng giọng đã có sẵn thay cho TTS. Thư mục chứa `<đoạn>.mp3` + `<đoạn>.json` gồm `text`, `chars`, `times`. Dùng được cho giọng tự thu, giọng làm ở công cụ khác, hoặc để so factory với pipeline cũ.
- `--draft-voice`: bỏ bước đổi giọng, ra bản nháp giọng tạm có cùng nhịp. Bản này không qua được cổng final.

## Đăng TikTok

Đăng qua plugin `tiktok`, dùng API chính thức của TikTok (Content Posting API, Direct Post).

**Cài một lần**

1. Tạo app ở developers.tiktok.com. Bật **Login Kit for Desktop** và **Content Posting API** (Direct Post), xin scope `user.info.basic` và `video.publish`.
2. Trong app, thêm redirect URI `http://127.0.0.1:3455/callback/`.
3. Điền `TIKTOK_CLIENT_KEY` và `TIKTOK_CLIENT_SECRET` vào `.env`.
4. Chạy `vf publish login phong302`. Trình duyệt mở trang TikTok; bạn đăng nhập và cho phép.
   - Token lưu ở `.secrets/` (gitignore, quyền 600) và tự gia hạn.
   - Refresh token sống 180 ngày; hết hạn thì đăng nhập lại.

**Mỗi tập**

1. `vf review <tập>`.
2. Trên trang: xem video, sửa caption, chọn ai được xem (bắt buộc tự chọn), chọn tương tác và nhãn, chọn đăng ngay hay theo lịch, tick câu đồng ý, rồi bấm **Duyệt & đăng**.
3. Đăng theo lịch: một job nền gọi `vf publish run-due` 10 phút một lần.
   - `vf publish scheduler` viết file launchd, rồi in ra lệnh bật. Bạn tự chạy lệnh đó; factory không tự cài gì vào hệ thống.
   - Lúc tới giờ đăng, máy phải bật và có mạng.
4. Không dùng trang web thì dùng lệnh:
   - `vf publish approve <tập> --privacy SELF_ONLY --when now`
   - `vf publish post <tập>`
   - thêm `--dry-run` để xem request mà không gửi.

**Chốt an toàn**

- Không có bản ghi đồng ý cho đúng file video (so sha256) thì không đăng.
- Không đăng trùng một video lên cùng tài khoản, trừ khi chạy với `--force`.
- Không đăng khi nhãn AI tắt mà pack bắt buộc bật.
- Nhãn Branded content không đi với chế độ riêng tư.
- Có giới hạn số bài mỗi ngày.
- Không đăng trước giờ đã hẹn.
- Mọi lần đăng được ghi ở `runs/<kênh>/posts.jsonl`.

**Giới hạn của TikTok (không phải của factory)**

- App chưa qua **audit** chỉ đăng được bài "Chỉ mình tôi", lên tài khoản đang để riêng tư, tối đa 5 người dùng mỗi 24 giờ. Đăng công khai lên @meocam.kechuyen cần app qua audit.
- Mỗi video vẫn cần một cú bấm của người: TikTok bắt người dùng tự chọn quyền riêng tư và đồng ý trước khi gửi.
- Ảnh bìa chỉ chọn được **một khung trong video** (`publish.cover_at_s`), không tải lên ảnh bìa riêng được.
- Chưa xác nhận: địa chỉ và tham số đổi token (`/v2/oauth/token/`). Trang tài liệu chặn trình đọc tự động; kiểm ở lần đăng nhập thật đầu tiên.

## Thêm một kênh mới

1. `vf new-pack ten-kenh` sao chép `packs/_template` thành `packs/ten-kenh/`.
2. Sửa `packs/ten-kenh/pack.json`. Mục nào bỏ trống sẽ lấy theo `vfactory/defaults.json`.
   - `channel`: tên, handle, series, ngôn ngữ, mẫu header (`"TÊN · TẬP {episode}"`).
   - `tokens`: `STYLE` và một token cho mỗi nhân vật (viết hoa, ví dụ `HERO`). `token_addenda` để nối thêm ghi chú mà không sửa token gốc.
   - `voice`: chuỗi `tts` → `convert` (đặt `null` nếu không đổi giọng) → `tempo`; `dialect.avoid` (từ cần tránh, kèm gợi ý thay); `check` (kiểm giọng sau khi đổi giọng).
   - `look`: màu, font (đặt file `.ttf` vào `fonts/`), vị trí chữ (`layout`), nhạc nền, độ to.
   - `captions`: số chữ mỗi dòng phụ đề, `replace` dùng chung cả kênh ("hai triệu" → "2 triệu").
   - `cards`: tên thẻ → kiểu `ledger` / `end`, cộng chữ chân thẻ. Muốn kiểu thẻ khác thì viết `cards.py` trong pack (xem `vfactory/render/cards.py`).
   - `qa`: mô tả phong cách cho Grok chấm ảnh và kiểm clip, trọng số điểm, khoảng độ dài video.
   - `publish`: tài khoản, hashtag, dòng ghi chú AI, nhãn, tương tác, lịch, số bài tối đa mỗi ngày, checklist.
   - `budget`: trần USD và trần credit mỗi tập.
3. Viết `episodes/tap-01.json` (xem mẫu `packs/_template/episodes/tap-01.json`), hoặc nhờ LLM viết nháp: `vf draft ten-kenh --slug tap-01 --brief "..."` (thêm `--mock` để thử không tốn tiền). Nháp ra file `tap-01.draft.json`; đọc, sửa, rồi đổi tên thành `tap-01.json`.
4. `vf validate`, rồi `vf run ... --mock` để xem bố cục chữ, nhịp và thẻ.
5. `vf sheets ten-kenh` tạo character sheet cho mọi nhân vật. Lệnh này tốn tiền, đi qua bộ chặn ngân sách, làm một lần cho cả kênh.
6. `vf publish login ten-kenh`, rồi chạy thật như mục "Làm một tập".

## Thêm một nhà cung cấp mới (ví dụ Kling, một TTS khác, một LLM khác)

1. Sao chép `plugins/_mau_video.py` thành `plugins/kling.py`.
   - Plugin đặt trong `plugins/` hoặc `packs/<kênh>/plugins/` được nạp tự động.
   - File có tên bắt đầu bằng `_` (file mẫu) bị bỏ qua.
2. Kế thừa lớp của năng lực đó trong `vfactory/providers/base.py` (`TTSProvider`, `ConvertProvider`, `ImageProvider`, `VideoProvider`, `VisionProvider`, `STTProvider`, `LLMProvider`, `PublishProvider`) và gắn `@register("video", "kling")`.
3. Khai báo khả năng trong `info`, ví dụ: video cho phép dài bao nhiêu giây (`durations`), TTS có trả mốc thời gian không (`timestamps`), cú pháp trỏ ảnh tham chiếu (`ref_token`). Viết `estimate()` theo bảng giá.
4. Quy tắc:
   - key đọc từ `os.environ` (điền trong `.env`), không bao giờ in ra;
   - trước mỗi lần gọi trả tiền, gọi `self.ctx.guard.check(...)`;
   - ghi chi phí thật bằng `self.ctx.ledger.add(...)`.
5. Chạy `vf providers` để thấy plugin trong danh sách, và chạy `pytest tests/test_providers_contract.py`.
6. Đổi `"provider": "kling"` trong pack. Lần gọi thật đầu tiên: xem chi phí ước tính ở cổng script trước khi duyệt.

## Phòng 302 trong factory

`packs/phong302/` được dịch từ `bible/bible.json` cũ:
- token giữ nguyên chữ;
- giọng: helios đổi sang Adam, tempo 1,1;
- 5 file tập, font, 6 character sheet đã duyệt.

Các phần này được chép bằng `vf import-legacy --from ~/Documents/phong302-pipeline --pack phong302`. Lệnh chỉ đọc thư mục cũ, chép thêm các clip mà các tập dùng lại, và chép giọng đã duyệt của 5 tập vào `tests/fixtures/legacy/` để so khớp.

**Test khớp:** chạy mock với giọng đã duyệt (`vf run packs/phong302/episodes/tap-04.json --mock --voice-replay tests/fixtures/legacy/tap-04/voice`), rồi so với `timeline.json` và `overlay_events.json` của pipeline cũ. Cả 5 tập đều khớp từng khung, và chữ trên hình khớp từng dòng (lệch ≤ 1 ms). Chạy lại cả 5 tập: `VF_PARITY_ALL=1 pytest tests/test_parity_phong302.py`.

Chuyển sản xuất Phòng 302 sang factory là quyết định riêng của bạn, cần báo trước hai session Kỹ thuật và Sản xuất. Khoá cache của factory khác pipeline cũ, nên các tập đã làm không chuyển sang được; tập mới làm từ đầu trong factory.

## Cấu trúc

```
vfactory/
  cli.py                 lệnh vf
  defaults.json          cấu hình mặc định (pack ghép đè lên)
  core/                  config (pack, tập, validate), runner, timeline, gates, ledger (+ chặn ngân sách), util
  stages/                script, voice, images, clips, assemble, publish, draft
  providers/             base (giao diện), registry, xai, elevenlabs, tiktok, mock, replay
  render/                overlays (chữ Pillow), cards (thẻ)
  qa/                    vo_check (kiểm giọng sau đổi giọng), final_check (định dạng, độ dài, độ to, vùng an toàn)
  review/                trang Duyệt & đăng (server chỉ chạy trên 127.0.0.1)
  legacy.py              chép từ phong302-pipeline, so khớp
packs/phong302/          pack đầu tiên
packs/_template/         pack mẫu cho kênh mới
plugins/                 plugin ngoài (_mau_video.py là mẫu)
tests/                   pytest (38 test)
runs/                    sản phẩm từng tập (gitignore)
```

## Test

```bash
.venv/bin/python -m pytest -q
```

Test không gọi được API trả tiền nào (không đọc `.env`, chặn mọi request ra ngoài 127.0.0.1). Test dùng plugin mock, máy chủ TikTok giả chạy trên 127.0.0.1, và thư mục `runs` tạm.

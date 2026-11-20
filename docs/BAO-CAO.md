# Báo cáo: Video Factory (20/11/2026)

Factory nằm ở `~/Documents/video-factory`, là một git repo riêng (**chưa commit**).

Factory được đóng gói lại từ pipeline Phòng 302. Pipeline cũ không bị sửa hay chạy gì; tôi chỉ đọc và chép file từ đó sang. Lúc build không gọi API trả tiền nào. Sau đó factory đã gọi xAI thật hai lần, tổng **$0,96**:
- **$0,72**: chạy thật tập mẫu, bạn đã đồng ý trước.
- **$0,24**: một test lỡ gọi xAI thật, bạn **không** đồng ý trước (xem mục "Sự cố chi phí").

## Sự cố chi phí ($0,24, ngày 20/11)

- **Chuyện gì xảy ra:** sau khi tôi chép key xAI vào `.env` của factory, một lần chạy bộ test đã gọi xAI thật: đọc 4 câu, 2 lần tạo ảnh, 2 lần Grok chấm điểm, tổng $0,24. Test đó vốn để kiểm "không có key thì dừng trước khi gọi API". Nhưng factory tự nạp key từ `.env`, nên lượt chạy đi tiếp tới cổng images.
- **Đã kiểm:** chỉ có test này tốn tiền. Các lần chạy test trước đều diễn ra lúc factory chưa có `.env`.
- **Đã sửa:** test giờ có ba lớp chặn:
  - không có key trong biến môi trường;
  - không đọc `.env` (`VF_NO_DOTENV`);
  - mọi request ra ngoài 127.0.0.1 đều bị chặn.

  Có test riêng kiểm ba lớp này (`tests/test_no_spend.py`). Đã chạy lại cả bộ, 38 test, không có lượt gọi trả tiền nào.

## Đã đóng gói

- **8 khâu, mỗi khâu có đầu vào và đầu ra rõ ràng:** nháp (LLM) → script → giọng → timeline → ảnh → clip → dựng → đăng.
  - Ba cổng duyệt: script, images, final. Cổng final gộp với nút "Duyệt & đăng".
  - Mọi thứ cache theo hash của đầu vào.
  - Sổ chi phí như pipeline cũ.
  - **Mới:** trần chi phí mỗi tập. Vượt trần thì factory dừng trước khi gọi API.
- **Plugin theo năng lực** (`tts`, `convert`, `image`, `video`, `vision`, `stt`, `llm`, `publish`):
  - **xAI**: TTS, ảnh, video, chấm ảnh/kiểm clip, STT, LLM. Port từ code đang chạy, giữ nguyên giới hạn thời gian gọi API ngày 18/11.
  - **ElevenLabs**: eleven_v4 và Voice Changer.
  - **TikTok**: đăng bài theo API chính thức.
  - **mock**: miễn phí.
  - **replay**: dùng giọng có sẵn.
  - Thêm Kling hay công cụ khác chỉ cần một file trong `plugins/`; mẫu ở `plugins/_mau_video.py`.
- **Channel pack:**
  - `packs/phong302/` dịch từ `bible.json`: token giữ nguyên chữ, giọng helios đổi sang Adam, tempo 1,1. Kèm 5 file tập, font, 6 character sheet đã duyệt, 13 clip dùng lại.
  - `packs/_template/` là pack mẫu cho kênh mới, có sẵn một tập mẫu.
- **Đăng TikTok** (theo yêu cầu bạn sửa trong design note):
  - Trang "Duyệt & đăng" chạy trên máy, làm đúng luật TikTok: quyền riêng tư không có mặc định, phải tick đồng ý, caption sửa được.
  - Đăng ngay, hoặc đăng đúng giờ theo lịch của kênh (thứ 2-4-6 lúc 12:00, lấy từ `LICH-DANG.md`).
  - Chặn đăng trùng, bắt buộc bật nhãn AI, giới hạn số bài mỗi ngày.
  - Mọi lần đăng ghi vào `runs/phong302/posts.jsonl`.
- **QA:**
  - Lint giọng Bắc, lint chuyển động, validate file tập miễn phí.
  - Grok chấm ảnh và kiểm clip.
  - Kiểm giọng sau khi đổi giọng (port `vocheck`).
  - **Mới:** kiểm final miễn phí (kích thước, fps, độ dài, độ to, phụ đề không lấn vùng nút của TikTok).
- **Tài liệu:** [README.md](../README.md) (có mục "Thêm một kênh mới" và "Thêm một nhà cung cấp mới"), [DESIGN.md](DESIGN.md).

## Kết quả kiểm

- **Khớp pipeline cũ, cả 5 tập.** Cách kiểm: dùng đúng file tập và giọng đã duyệt, chạy mock, rồi so với file của pipeline cũ.
  - Timeline khớp từng khung.
  - Chữ trên hình khớp từng dòng, lệch tối đa 1 ms: Tập 1 có 102 dòng, Tập 2 có 86, Tập 3 có 86, Tập 4 có 91, Tập 5 có 88.
  - Độ dài bằng bản thật: 88,6 / 78,4 / 75,0 / 74,4 / 76,7 giây.
  - So khung hình Tập 4: header, nhãn, phụ đề, popup, thẻ Sổ Mèo và clip thư viện trùng nhau.
- **Mock thuần** (giọng "Linh" của macOS) chạy trọn tập mẫu: ra MP4 16,6 giây, gói đăng, và "đăng" bằng plugin mock.
- **38 test pytest đều đạt.** Test dùng mock và một máy chủ TikTok giả chạy trên 127.0.0.1. Phần đăng có test cho: đăng trùng, thiếu nhãn AI, chưa chọn quyền riêng tư, chưa tới giờ, video đổi sau khi duyệt, hết hạn token.
- **Chạy thật tập mẫu với xAI (20/11, bạn đồng ý mức ~$0,65):** ra MP4 16,9 giây, 1080×1920, 30 fps, BT.709, −16,5 LUFS. Thật tốn **$0,72** (giá ảnh, video, chấm điểm lấy từ API).
  - Đã chạy thật qua plugin xAI: TTS helios, character sheet, ảnh có ảnh tham chiếu, Grok chấm ảnh, video lite 720p, Grok kiểm clip.
  - Kiểm clip bắt được lỗi ở clip đầu: cán dù biến dạng, tay buông dù, mức lỗi 6/10. Factory tự tạo lại, bản mới sạch (0/10). Lượt tạo lại này tốn thêm $0,16, là lý do vượt ước tính.
  - Cổng final của tập mẫu để bạn tự duyệt. Không có gì được đăng.
- **Chi phí ước tính cho lần chạy thật**, xem ở cổng script (không tốn tiền):
  - Tập 5 trong factory: ước tính $3,98 + khoảng 1.433 credit. Thực tế ở pipeline cũ là $4,34 (gồm 5 clip phải làm lại) và 809 credit.
  - Tập mẫu: khoảng $0,53, cộng khoảng $0,11 cho character sheet làm một lần.

## Phát hiện ở pipeline cũ (chưa sửa bên đó)

**Lỗi màu.** Thẻ Sổ Mèo (nền kem `#FFF4E3`) trên video đã đăng hiện thành màu xám xanh (231,228,207). Các shot ảnh tĩnh (`animate: "still"`) cũng bị lệch màu như vậy.

- Nguyên nhân: video bị gắn nhãn màu BT.709, nhưng ảnh RGB lại được đổi sang video theo chuẩn BT.601, là mặc định của ffmpeg.
- Factory đã sửa: thẻ ra (253,242,223). Clip AI và nhãn chữ vẫn trùng từng điểm ảnh với bản cũ.
- Nên báo session Kỹ thuật nếu muốn sửa cho Tập 6.

## Không làm (bỏ lại)

- Các script thử nghiệm một lần: `run_tests.py voice/character`, `review_vo.py`, `tone_probe.py`, `make_accent_test.py`.
- Plugin cho dịch vụ đăng bài bên thứ ba (bạn chọn API chính thức). Kling chỉ có khung mẫu. Chưa có YouTube Shorts, Facebook Reels.
- Hai việc API TikTok không làm được, nên vẫn làm tay:
  - **ghim bình luận**;
  - **tải lên ảnh bìa riêng**: API chỉ chọn được một khung trong video (`publish.cover_at_s`).
- Cache của pipeline cũ không dùng lại được, vì khoá cache khác nhau. Các tập đã làm ở bên cũ thì ở lại bên cũ.
- Chưa chuyển Phòng 302 sang factory. Tập 6 (hạn 26/11) vẫn làm bằng pipeline cũ.

## Chưa kiểm

- **Plugin ElevenLabs (đổi giọng sang Adam) chưa gọi thật lần nào trong factory.** Tập mẫu không có bước đổi giọng. Plugin xAI thì đã chạy thật (xem mục trên), riêng STT và LLM của xAI chưa gọi.
- **Plugin TikTok chưa gọi thật lần nào.**
  - Mới chỉ test với máy chủ giả.
  - Địa chỉ đổi token (`/v2/oauth/token/`) chưa xác nhận, vì trang tài liệu chặn trình đọc tự động.
  - App chưa qua audit thì chỉ đăng được bài "Chỉ mình tôi" lên tài khoản riêng tư.
- **Kiểm giọng sau khi đổi giọng chưa chạy thật** (cần STT, khoảng $0,005 mỗi tập).
- **Prompt Grok chấm ảnh và kiểm clip đổi chữ rất nhẹ** để dùng được cho mọi kênh, nên điểm có thể lệch chút so với bên cũ.
- **Job nền đăng theo lịch (launchd) chưa cài, chưa thử.** Viết nháp bằng LLM mới chỉ thử mock.
- **Trang review mới thử trên trình duyệt của app** (chế độ tối), chưa thử Safari.

## Việc tiếp theo cần bạn quyết

1. (Đã làm ngày 20/11) Chạy thật tập mẫu: $0,72.
2. Tạo app trên developers.tiktok.com, điền key vào `.env`, chạy `vf publish login`, rồi nộp audit.
3. Chuyển Phòng 302 sang factory: là quyết định riêng, cần làm cùng session Kỹ thuật và session Sản xuất.

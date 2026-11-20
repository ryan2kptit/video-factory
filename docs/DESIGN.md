# Video Factory: design note (bạn duyệt 20/11/2026, đã build; kết quả ở [BAO-CAO.md](BAO-CAO.md))

Mục tiêu: đóng gói pipeline Phòng 302 thành một "nhà máy" dùng lại được. Một kênh mới chỉ cần một **channel pack** (bible, nhân vật, giọng, font, thẻ, luật phụ đề). Một công cụ mới (Kling, TTS khác, LLM khác) chỉ cần một **provider plugin**. Phần lõi (cache, sổ chi phí, cổng duyệt, timeline, dựng video) viết một lần, dùng chung.

Nguồn: `~/Documents/phong302-pipeline` (chỉ đọc, không sửa, không chạy gì ở đó). Phòng 302 là pack đầu tiên. Chuyển sản xuất Phòng 302 sang factory là quyết định riêng của bạn, làm sau, cùng hai session Kỹ thuật và Sản xuất.

---

## 1. Các khâu và hợp đồng (contract)

Mỗi khâu nhận đầu vào rõ ràng, trả đầu ra rõ ràng (file + JSON mô tả), và có khoá cache riêng. Khâu sau không cần biết khâu trước dùng nhà cung cấp nào.

| # | Khâu | Đầu vào | Đầu ra | Cổng duyệt |
|---|---|---|---|---|
| 0 | **draft** (tuỳ chọn, mới) | brief 1–3 câu + pack | `episodes/<tập>.draft.json` do LLM viết, theo đúng schema | không tự duyệt; bạn sửa rồi đổi tên |
| 1 | **script** | file tập + pack | `review/script.md`: lời, bảng shot, cảnh báo lint, **chi phí ước tính** | **script** (chưa tốn tiền) |
| 2 | **voice** | các đoạn lời | mỗi đoạn: `audio.mp3` + mốc thời gian từng ký tự + `speech_end` | — |
| 3 | **timeline** | độ dài từng đoạn lời + shot | `timeline.json`: số khung mỗi shot, giờ bắt đầu từng đoạn, khoảng lặng cú lật | — |
| 4 | **images** | prompt shot + ảnh nhân vật | ứng viên mỗi shot, điểm chấm, ảnh được chọn | **images** |
| 5 | **clips** | ảnh được chọn + motion + độ dài cần | clip câm mỗi shot, `clips_qa.md` | — |
| 6 | **assemble** | timeline + giọng + clip | `out/<tập>.mp4`, `report.json`, `final_frames.jpg`, `final_check.md` | **final** → `.APPROVED` |
| 7 | **publish** (mới) | video đã duyệt + gói đăng (caption, ảnh bìa, nhãn, giờ đăng) | bài trên TikTok: `post_id`, link, `out/publish/result.json` | **"Duyệt & đăng"**: một cú bấm, gộp với cổng final |

Chi tiết hợp đồng từng khâu:

- **voice** = chuỗi bước, mỗi bước một plugin:
  1. `tts`: chữ → âm thanh + mốc ký tự (ví dụ xAI `helios`).
  2. `convert` (tuỳ chọn): âm thanh → âm thanh cùng nhịp (ElevenLabs Voice Changer sang Adam).
  3. `tempo` (ffmpeg, miễn phí): Phòng 302 dùng 1,1.

  Nếu TTS nào không trả mốc thời gian, lõi lấy mốc từ plugin `stt` (nếu có), hoặc chia đều theo ký tự. `--draft-voice` bỏ bước 2 (giọng tạm, cùng nhịp, không qua được cổng final), giống pipeline cũ.
- **timeline**: giữ nguyên thuật toán cũ (độ dài shot = lời + nghỉ, làm tròn theo khung 30 fps, 0,5 giây lặng trước cú lật, thẻ có độ dài cố định).
- **images**: ảnh nhân vật (character sheet) làm một lần cho cả pack, lưu trong pack. Mỗi shot tạo N ứng viên, có ảnh tham chiếu; plugin `vision` chấm theo **thang điểm của pack**. Giữ `overrides.json` để chọn tay, `image_variant`, `image_fix`, `extra_refs`.
- **clips**: plugin `video` tạo clip từ ảnh, lưu `request_id` trước khi chờ (bị ngắt thì chờ tiếp đúng job đó). Plugin `vision` xem 6 khung để kiểm lỗi; clip lỗi từ mức 5 trở lên được tạo lại 1 lần với câu sửa. Giữ đủ các cách làm cũ: `reuse`, `source_clip`, `montage`, `animate: still`, và dùng lại clip ở độ dài khác (làm chậm tối đa 15% hoặc giữ khung cuối).
- **assemble**: ghép video, vẽ chữ bằng Pillow (ffmpeg máy này không có libass), trộn tiếng (giọng, tiếng ding, nhạc nền −20 dB, tắt nhạc ở cú lật), xuất 1080×1920 30 fps H.264, −16 LUFS.
- **publish**: tự đăng qua plugin `publish` (TikTok trước), xem mục 9.

---

## 2. Provider plugin

Lõi chỉ nói chuyện với **năng lực** (capability), không với tên hãng:

| Năng lực | Hàm chính | Nhà cung cấp hôm nay |
|---|---|---|
| `llm` | `complete_json(prompt, schema)` | xAI Grok |
| `tts` | `synthesize(text, voice, lang, speed)` → audio + mốc ký tự | xAI `/v1/tts`; ElevenLabs eleven_v4 (text-to-dialogue) |
| `convert` | `convert(audio, voice, settings)` → audio cùng nhịp | ElevenLabs speech-to-speech |
| `image` | `generate(prompt, n, ratio)`, `edit(prompt, refs, n, ratio)` | xAI grok-imagine-image |
| `video` | `start(prompt, image, seconds, res)` → job; `wait(job)` → file | xAI grok-imagine-video-1.5(-lite) |
| `vision` | `ask_json(prompt, images)` | xAI Grok vision |
| `stt` | `transcribe(audio)` → chữ (+ mốc từ nếu có) | xAI `/v1/stt` |
| `publish` | `account()`, `post(video, caption, cover_at, labels, privacy)` → post id; `status(post)` | TikTok Content Posting API (mới); sau này YouTube Shorts, Facebook Reels |

- Mỗi plugin khai báo những gì nó làm được: số ảnh tham chiếu tối đa, độ dài video cho phép, có trả mốc thời gian không, bảng giá. Lõi dùng các thông tin này để ước tính chi phí và kiểm tra trước khi gọi.
- Mỗi lần gọi trả tiền đều ghi vào sổ chi phí qua một hàm chung, và đi qua **bộ chặn ngân sách** (mục 6).
- Pack chọn plugin theo từng khâu, ví dụ `"video": {"provider": "xai", ...}`. Muốn đổi sang Kling thì viết `plugins/kling.py` và đổi thành `"provider": "kling"`. Không phải sửa lõi.
- Plugin dựng sẵn: `xai`, `elevenlabs`, `mock` (miễn phí), `replay` (lấy giọng có sẵn từ file: giọng tự thu, hoặc giọng của pipeline cũ để test).
- Có bộ test hợp đồng: plugin mới chạy qua bộ test này (với dữ liệu giả, không tốn tiền) để chắc đầu ra đúng dạng.
- Kling và các TTS khác: **chỉ có khung mẫu** `plugins/_mau_video.py` cùng hướng dẫn, chưa nối API thật.

---

## 3. Channel pack

Mỗi kênh là một thư mục `packs/<kênh>/`:

```
packs/phong302/
  pack.json        bible của kênh (bên dưới)
  fonts/           font của kênh (Be Vietnam Pro, OFL)
  characters/      character sheet đã chọn (làm một lần, dùng cả mùa)
  library/         clip dùng lại nhiều tập (Mèo Cam ở cửa sổ...)
  music/           nhạc nền (tuỳ chọn)
  episodes/        file từng tập
  cards.py         (tuỳ chọn) kiểu thẻ riêng của kênh
```

`pack.json` gồm:

- **channel**: tên, handle, ngôn ngữ (`vi`), series, mẫu header (`"PHÒNG 302 · TẬP {episode}"`).
- **style tokens**: `[STYLE]`, nhân vật `[MEO]`, `[MINH]`… và phần nối thêm (`token_addenda`). Prompt character sheet cũng ở đây.
- **voice**: chuỗi `tts` → `convert` → `tempo`, khoảng nghỉ, `tag_map`, và cách kiểm giọng (`vo_check`, `watch_words`).
- **language rules**: danh sách từ cần tránh (giọng Bắc: tui→tôi, vô→vào…), luật lint chuyển động (máy đứng yên, tay giữ đồ, không cử chỉ ngón tay).
- **captions**: số chữ tối đa mỗi dòng, `caption_replace` dùng chung cả kênh ("Phòng ba linh hai" → "Phòng 302"). File tập có thể thêm.
- **look**: kích thước, fps, màu, font, vị trí phụ đề/nhãn/header/popup, âm lượng nhạc, tiếng ding.
- **cards**: thẻ "Sổ Mèo" và end card, khai báo bằng kiểu thẻ có sẵn (`ledger`, `end`) cộng chữ chân thẻ, hoặc bằng `cards.py` riêng.
- **qa**: mô tả phong cách cho Grok chấm ảnh/kiểm clip, trọng số điểm, ngưỡng lỗi, câu sửa.
- **providers + models** cho từng khâu, `api_limits`.
- **gates**: danh sách cổng (mặc định `script, images, final`).
- **publish**: plugin và tài khoản đăng, mẫu caption, hashtag, dòng ghi chú AI, nhãn (AI bắt buộc bật, "Your brand"), duet/stitch/bình luận, lịch đăng (ví dụ thứ 2-4-6 lúc 19h30), giây lấy ảnh bìa, số bài tối đa mỗi ngày, `auto` (gộp duyệt final với đăng). Quyền riêng tư không có giá trị mặc định (luật TikTok, mục 9).
- **budget**: trần chi phí mỗi tập (USD, credit ElevenLabs).

Thứ tự ghép cấu hình: mặc định của factory → `pack.json` → file tập. Ghép theo từng mục con, nên một tập chỉ cần sửa đúng một thông số.

---

## 4. File tập (episode spec)

- Giữ **đúng định dạng file tập Phòng 302 hiện tại**: `segments`, `shots`, `caption_replace`, `twist_segment`, `tag/tags`, `popups`, thẻ `type: "card"`, `take`, `keep_audio`, `sts_render`, `sts`. File `tap-01..05.json` chạy được không cần sửa.
- Thêm: `spec_version`, khối `publish` (caption riêng của tập), `header` có thể bỏ trống để lấy mẫu của pack.
- Đường dẫn clip cũ dạng `episodes/tap-01/work/clips/x.mp4` được hiểu thành `runs/phong302/tap-01/work/clips/x.mp4`. Cách khuyên dùng từ nay: `library/<tên>.mp4`.
- `vf validate <tập>` kiểm miễn phí: id trùng, shot gọi đoạn lời không có, thiếu prompt, thẻ không có kiểu, clip nguồn không tồn tại, chữ popup quá dài, cộng lint giọng và lint chuyển động.

---

## 5. Cổng duyệt

- Như cũ: chạy tới cổng kế tiếp thì dừng; `--approve script|images|final` để đi tiếp; `--yes` bỏ qua cổng (không khuyên).
- Mới: file duyệt ghi kèm **hash của thứ đã duyệt**. Nếu bạn sửa kịch bản sau khi duyệt, lần chạy sau báo "kịch bản đã đổi sau khi duyệt", nhưng không chặn (Sản xuất hay sửa motion rồi chạy lại). Bật `gates.strict` nếu muốn chặn hẳn.

---

## 6. Cache, sổ chi phí, bộ chặn ngân sách

- **Cache theo hash**: mọi file sinh ra được lưu theo hash của đầu vào (prompt, ảnh tham chiếu, model, thông số, tên plugin). Chạy lại thì bước nào có file rồi sẽ bỏ qua; sửa một prompt thì chỉ shot đó làm lại. Giữ hai cơ chế cũ: tải file về ngay và lưu `request_id` trước khi chờ video.
- Thư mục chạy tách khỏi pack: `runs/<kênh>/<tập>/{work,review,out,gates}`. Pack là "mã nguồn", `runs/` là sản phẩm (không đưa vào git).
- Khoá cache của factory **không trùng** với pipeline cũ. Vì vậy factory không đọc được thư mục `work/` cũ. Những gì cần dùng lại (character sheet, clip thư viện) thì `vf import-legacy` sao chép sang pack (chỉ đọc từ thư mục cũ).
- **Sổ chi phí**: `runs/<kênh>/<tập>/cost_ledger.jsonl`, cùng dạng cũ (USD lấy từ API nếu có, không thì theo bảng giá, credit ElevenLabs ghi riêng). `vf cost <kênh>` cộng cả kênh.
- **Bộ chặn ngân sách (mới)**: trước mỗi lần gọi trả tiền, lõi so tổng đã tiêu + ước tính với trần của tập (`budget.max_usd`, `budget.max_credits`). Vượt trần thì dừng và báo, không gọi. Duyệt cổng script nghĩa là đồng ý mức ước tính đó.
- Giữ luật cũ chặn file tập có dấu chấm trong tên (bản sao như `tap-01.v3.json` sẽ mua lại mọi thứ vào thư mục rỗng). Riêng `*.draft.json` chỉ được validate, không được chạy.

---

## 7. Mock mode (miễn phí)

- `--mock` thay mọi plugin bằng bản giả: giọng macOS "Linh" (hoặc tiếng bíp), ảnh màu phẳng có ghi số shot, clip là ảnh zoom chậm, Grok chấm điểm cố định. Chạy trọn từ đầu đến MP4, không gọi mạng, không cần key.
- `--voice-replay <thư mục>` dùng giọng có sẵn (âm thanh + mốc ký tự) thay cho giọng giả. Đây là cách **kiểm factory khớp pipeline cũ**: lấy đúng bản giọng Tập 4 đã duyệt, chạy mock, rồi so `timeline.json` và `overlay_events.json` với bản của pipeline cũ.
- Mock chạy vào `runs/<kênh>/<tập>__mock/`, character sheet giả để riêng, không lẫn với thật.

---

## 8. Các bước QA

| Lúc | Kiểm gì | Tốn tiền? |
|---|---|---|
| Cổng 1 | validate file tập, lint giọng địa phương, lint chuyển động, độ dài chữ trên hình | không |
| Ảnh | Grok chấm mặt/trang phục/phong cách/cảnh, trừ điểm chữ lạ, viền, sai tỉ lệ | có (rẻ) |
| Clip | Grok xem 6 khung: đồ lơ lửng, tay, biến dạng, chữ, nhép miệng, vật lạ, chuyển động ngoài ý | có (rẻ) |
| Giọng | (khi có bước convert) STT so bản gốc với bản đổi giọng + đo cao độ tên nhân vật → `vo_check.md` | có (~$0,005/tập) |
| Final (mới) | ffprobe đúng 1080×1920 30 fps, độ dài trong khoảng của pack, độ to ~−16 LUFS, phụ đề nằm trong vùng an toàn → `final_check.md` | không |

QA chỉ gợi ý. Người duyệt cổng final quyết định.

---

## 9. Đăng bài tự động (publish)

Đăng bài là năng lực `publish`, cũng là một plugin như các khâu khác.

**Luồng đăng**

1. **Chuẩn bị gói đăng** (tự động, ngay sau khi dựng xong):
   - caption: khối `publish` của tập, thêm hashtag và dòng ghi chú AI của pack;
   - ảnh bìa: khung ở giây do pack hoặc tập chọn;
   - nhãn: AI-generated, "Your brand";
   - duet/stitch/bình luận, giờ đăng (theo lịch của pack hoặc giờ riêng của tập), tài khoản đăng.
2. **Trang "Duyệt & đăng"** (`vf review <tập>`, trang web chạy trên máy bạn). Trang hiện:
   - video và ảnh bìa;
   - caption, sửa được;
   - tên tài khoản sẽ đăng;
   - ô chọn quyền riêng tư, không có giá trị mặc định;
   - câu đồng ý của TikTok;
   - kết quả QA còn treo, nếu có.

   Bấm **"Duyệt & đăng"** là vừa duyệt cổng final, vừa đồng ý đăng. Pack đặt `publish.auto: false` thì hai việc này tách ra.
3. **Đăng ngay, hoặc xếp hàng đợi theo giờ.** Một job nền trên máy (launchd, 10 phút chạy một lần) gọi `vf publish run-due` để đăng những bài đã đến giờ. Lúc đó máy phải bật và có mạng.
4. **Sau khi đăng:** factory hỏi TikTok tới khi bài xử lý xong, rồi lưu `post_id`, link, giờ đăng và các nhãn đã gửi vào `out/publish/result.json` và sổ đăng bài của kênh (`runs/<kênh>/posts.jsonl`).

**Vì sao vẫn cần một cú bấm cho mỗi video.** Đây là luật của TikTok cho mọi app đăng bài qua API, không phải lựa chọn của factory. Theo [Content Sharing Guidelines](https://developers.tiktok.com/doc/content-sharing-guidelines):
- người dùng phải tự chọn quyền riêng tư, và ô chọn không được có giá trị mặc định;
- phải có câu xin đồng ý ngay trước nút đăng;
- caption và hashtag phải sửa được trước khi đăng;
- app chỉ được gửi video lên sau khi người dùng đồng ý.

App làm sai các điểm này sẽ không qua được vòng audit của TikTok. Ngoài ra, nhãn AI và nhãn quảng cáo không gỡ được sau khi đăng, nên cú bấm này cũng là chốt an toàn cuối.

**Các chốt an toàn khác**

- **Không đăng trùng:** mỗi bài được ghi theo sha256 của video cộng tài khoản. Video đã đăng thì factory từ chối, trừ khi chạy với `--force`.
- **Kiểm trước khi gửi:**
  - video đúng là bản đã duyệt (so sha256);
  - nhãn AI đang bật (pack bắt buộc);
  - nhãn quảng cáo đúng như pack quy định;
  - caption không quá giới hạn;
  - chưa vượt số bài tối đa mỗi ngày.
- **Chạy thử:** `--dry-run` (hoặc plugin `mock`) ghi ra đúng request sẽ gửi, nhưng không gửi gì.

**Plugin đăng bài**

- **`tiktok`: API chính thức** (Content Posting API, chế độ Direct Post).
  - Cài một lần:
    - bạn tạo app trên developers.tiktok.com;
    - điền client key và client secret vào `.env`;
    - đăng nhập TikTok một lần trên trình duyệt (OAuth).
  - Token lưu trên máy, đã gitignore, tự gia hạn.
  - Gửi kèm: caption, quyền riêng tư, duet/stitch/bình luận, nhãn "Your brand" (`brand_organic_toggle`), nhãn AI, giây lấy ảnh bìa.
  - **Giới hạn lớn: phải qua audit mới đăng công khai được.**
    - App chưa qua audit chỉ đăng được bài riêng tư (SELF_ONLY), và tài khoản đăng phải đang để riêng tư. Đăng lên tài khoản công khai bị từ chối với lỗi 403 ([TikTok, Get Started](https://developers.tiktok.com/doc/content-posting-api-get-started)).
    - @meocam.kechuyen là tài khoản công khai, nên phải qua audit thì factory mới đăng công khai lên đó được.
    - TikTok không công bố thời gian audit. Một số dịch vụ bên thứ ba nói khoảng 2–6 tuần ([bundle.social](https://bundle.social/blog/tiktok-api-approval)).
  - Trường bật nhãn AI (`is_aigc`) tôi mới thấy trong tài liệu của bên thứ ba. Tôi sẽ đối chiếu với tài liệu chính thức khi viết plugin.
- **`mock`:** không gửi gì, dùng để test.
- **Dịch vụ đăng bài có app đã được TikTok duyệt sẵn** (loại Ayrshare, upload-post, Postiz cloud): **không làm đợt này** (20/11 bạn chọn API chính thức). Cấu trúc plugin vẫn cho thêm sau, nếu chờ audit lâu quá.
  - Lợi: đăng công khai được ngay, không phải chờ audit.
  - Hại: tốn phí hằng tháng, và video đi qua máy chủ của họ.
- **Sau này:** YouTube Shorts và Facebook Reels cũng sẽ là plugin `publish`.

**Phòng 302:** hiện bạn đăng tay theo gói do session Vận hành kênh chuẩn bị (`DANG-BAI.md`, `LICH-DANG.md`). Cho factory đăng Phòng 302 là quyết định riêng của bạn. Nếu làm, nên báo session đó trước để hai bên không cùng đăng một tập.

---

## 10. Thêm một kênh mới

1. `vf new-pack ten-kenh`: sao chép pack mẫu.
2. Sửa `pack.json`: tokens, nhân vật, giọng, màu, font, thẻ, luật ngôn ngữ, caption, ngân sách.
3. Viết `episodes/tap-01.json` (hoặc `vf draft` từ brief).
4. `vf validate`, rồi `vf run ... --mock` để xem bố cục chữ, nhịp, thẻ. Miễn phí.
5. `vf sheets ten-kenh`: tạo character sheet (có ước tính chi phí, cần bạn đồng ý).
6. Nối tài khoản đăng: `vf publish login <kênh>` (đăng nhập TikTok một lần).
7. `vf run ...` thật, qua cổng script và images, rồi bấm "Duyệt & đăng" trên trang review.

## 11. Thêm một nhà cung cấp mới

1. Sao chép `plugins/_mau_video.py` (hoặc mẫu tts/image…) thành `plugins/kling.py`.
2. Viết các hàm của năng lực đó, khai báo khả năng và bảng giá, ghi chi phí qua hàm chung.
3. `vf providers`: thấy plugin mới trong danh sách.
4. Chạy bộ test hợp đồng với dữ liệu giả.
5. Đổi `"provider"` trong pack. Lần gọi thật đầu tiên: ước tính chi phí, chờ bạn đồng ý.

---

## 12. Cấu trúc mã

```
video-factory/
  vfactory/
    cli.py                  vf run|status|validate|review|publish (login, run-due, --dry-run)|sheets|draft|new-pack|providers|cost|import-legacy
    core/   config.py (ghép cấu hình, validate), cache.py, ledger.py (+ bộ chặn ngân sách), gates.py, timeline.py, runner.py
    stages/ script.py, voice.py, images.py, clips.py, assemble.py, publish.py (gói đăng, hàng đợi, chống trùng), draft.py
    providers/ base.py (giao diện năng lực), registry.py, xai.py, elevenlabs.py, tiktok.py, mock.py, replay.py
    review/ trang "Duyệt & đăng" (máy chủ web nhỏ chỉ chạy trên máy, không thư viện ngoài)
    render/ overlays.py, cards.py, ffmpeg.py
    text/   timing.py (mốc ký tự, phụ đề), lint.py
    qa/     vo_check.py, final_check.py
    defaults.json
  packs/phong302/  pack đầu tiên
  packs/_template/ pack mẫu cho kênh mới
  plugins/         plugin ngoài (mẫu)
  tests/           pytest: đơn vị + test hợp đồng plugin + test khớp Phòng 302
  runs/            (gitignore) sản phẩm từng tập
  .env.example     XAI_API_KEY=, ELEVENLABS_API_KEY= (bạn tự điền .env, đã gitignore)
```

Python 3.13, cùng thư viện với pipeline cũ (requests, Pillow, python-dotenv, numpy, fonttools) + pytest.

---

## 13. Tiêu chí xong

1. `pytest` xanh: đơn vị (mốc thời gian, phụ đề, timeline, ghép cấu hình, cache, ngân sách, cổng), hợp đồng plugin, validate cả 5 file tập Phòng 302.
2. **Test khớp**: chạy mock + giọng replay cho Tập 4 (và Tập 1, 5 nếu lấy được giọng). `timeline.json` khớp từng khung với bản cũ; `overlay_events.json` khớp chữ và giờ (lệch ≤ 1 ms); MP4 ra 1080×1920 30 fps, độ dài bằng bản cũ ±0,05 giây.
3. Mock thuần (giọng giả) chạy trọn một tập: ra MP4, gói đăng, và "đăng" bằng plugin mock.
   - Có test cho các trường hợp: đăng trùng bị chặn; thiếu nhãn AI bị từ chối; chưa chọn quyền riêng tư thì không đăng; bài chưa tới giờ không bị đăng sớm.
   - Plugin `tiktok` được test với máy chủ TikTok giả: đúng thứ tự gọi, đúng tham số, xử lý lỗi 403 của app chưa audit.
4. README có hướng dẫn "thêm kênh" và "thêm nhà cung cấp"; báo cáo ngắn tiếng Việt.

## 14. Không làm trong đợt này

- Không gọi API trả tiền nào. Plugin xAI/ElevenLabs được port từ mã đang chạy, nhưng **chưa chạy thật trong factory**: lần chạy thật đầu tiên cần bạn đồng ý mức chi phí.
- Không đăng thật lên TikTok trong đợt này. Plugin `tiktok` được viết theo tài liệu và test với máy chủ giả. Lần đăng thật đầu tiên cần ba thứ: app TikTok của bạn, bạn đăng nhập, và bạn tự bấm "Duyệt & đăng". Tôi không đăng thay.
- Không sửa Claude Doc, không đụng file của các session khác.
- Không port các script thử nghiệm một lần (`run_tests.py voice/character`, `review_vo.py`, `tone_probe.py`, `make_accent_test.py`). Chỉ port `vocheck`, vì nó là bước QA thường trực.
- Kling/TTS khác: chỉ khung mẫu.
- Không chuyển Phòng 302 sang factory. Tập 6 (hạn thứ Năm 26/11) vẫn làm bằng pipeline cũ.

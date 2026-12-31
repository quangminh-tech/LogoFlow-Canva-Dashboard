# LogoFlow v2 — Claude → Python → Canva | 161–END

Dashboard riêng tư chạy trên Render. Chỉ xử lý STT >= 161 tới dòng cuối Excel.
Danh sách hiện tại: 161–208 (48 công ty). Không có dữ liệu khách hàng, token
hay mật khẩu thật trong repo. Không gọi API Claude, Gemini hoặc Canva REST
trong luồng giao diện mặc định.

## A. Deploy nhanh trên GitHub + Render

1. Giải nén đầy đủ ZIP (kể cả .github). Thay nội dung repo LogoFlow cũ bằng
   thư mục này, giữ Git history. Commit/push lên GitHub private.
2. Render → service logoflow → Manual Deploy → Deploy latest commit. Nếu là
   service mới: New → Blueprint hoặc Web Service, Docker, root của repo.
3. Environment: ADMIN_USERNAME=admin, ADMIN_PASSWORD (ít nhất 12 ký tự,
   không commit), PORT mặc định 10000. DATA_DIR=/app/data.
   Không cần GEMINI_API_KEY/CANVA_CLIENT_ID/CANVA_CLIENT_SECRET.
4. Đợi health /healthz OK, mở dashboard bằng tài khoản admin.
   Free Render dùng đĩa tạm: tải checkpoint khi xử lý xong. Nếu dùng disk
   persistent, cấu hình DATA_DIR trỏ đúng mount và PERSISTENT_STORAGE=true.
   Render có thể sleep hoặc thiếu RAM khi dùng Chromium/rembg; ưu tiên file
   logo CSV/ZIP trực tiếp, 1–2 workers và tắt AI tách nền.

### Sửa lỗi Render ModuleNotFoundError: compose
Upload **toàn bộ** mã nguồn mới lên cùng thư mục Dockerfile trong GitHub.
Kiểm tra GitHub có app.py, compose.py, claude_import.py, engine.py, engine_hotfix.py,
requirements.txt, Dockerfile và static/ ngay ở root service.
Không chỉ thay app.py. Dockerfile mới COPY toàn bộ mã nguồn và kiểm tra import
ngay khi build, nên thiếu module sẽ báo lỗi ở build thay vì restart liên tục.
Render → Manual Deploy → Clear build cache & deploy (nếu có). Kiểm tra commit
mới nhất và Root Directory trỏ đúng thư mục chứa Dockerfile.

## B. Chạy với Claude (không API)

- Tải Excel gốc (STT, Tên công ty, Tên viết tắt) vào **Nạp Excel**.
- Nạp **ZIP / CSV** của Claude vào dashboard. CSV UTF-8 có cột
  STT, company_name, website, logo_url, filename, status.
  Tên đối chiếu với Excel (bỏ qua hoa/thường và khoảng trắng lặp).
  Chấp nhận CSV có URL rỗng. ZIP chứa PNG/JPG/WebP/SVG có tên bắt đầu
  bằng STT, hoặc có manifest CSV ánh xạ filename. Không có ảnh thật thì
  cần URL website hoặc URL ảnh. Các logo đã duyệt không bị ghi đè.
- Bấm **161–END (tự động)** rồi **Chạy tự động**. Python ưu tiên ảnh
  nhập sẵn, tiếp theo URL logo, website HTML/inline SVG, Chromium nếu cần.
  Logo được chuẩn hóa PNG trong suốt 750×300, giữ tỷ lệ, không tạo lại logo.
  Chỉ bật "AI local tách nền khó" nếu cần; có thể tải model và tốn RAM.
- Không có website/ảnh: ghi thiếu nguồn, không bịa. Gặp lỗi: sửa URL trong
  Kiểm tra hoặc nhập CSV bổ sung, tick Thử lại logo lỗi. Dừng phiên không
  khởi chạy phiên thứ hai, dừng sau nhóm đang xử lý.
- Duyệt logo bằng mắt, đặc biệt trường hợp logo gần giống, logo trắng,
  có viền trắng hoặc nguồn chưa xác minh. Chỉ logo duyệt được xuất.

## C. Chèn thẳng Canva, giữ các trang gốc (Inside Canva SDK)

Thiết kế mục tiêu: https://www.canva.com/design/DAHfShY8OoU/akjpJAs1u9HX4zSQ8tZ-SQ/edit.
Đã kiểm tra qua link chia sẻ: trang 1 và 48 có kích thước 1920×1080,
không có trang 49 trong kết quả. Cần đối chiếu tên từng trang (chưa xác
minh tên 48 trang).

App nguồn ở canva-app/app.tsx. Chạy trong Canva editor, không gọi OAuth
REST riêng từ Render. Cần quyền chỉnh sửa thiết kế và Canva Developer
Portal cho phép thiết lập app/preview. Không vượt qua MFA hoặc hạn chế
gói tài khoản; nếu portal vẫn chặn, dùng cách D hoặc E.

### Cài app một lần
1. Repo GitHub → Actions → Build Canva app → Run workflow. Workflow
   lấy starter kit chính thức và build bundle; tải artifact app.js.
   Nếu chạy thủ công: clone https://github.com/canva-sdks/canva-apps-sdk-starter-kit
   rồi chép canva-app/app.tsx vào src/app.tsx, npm ci, canva apps build
   (cài Canva CLI theo docs). Kiểm tra lỗi type/build nếu SDK thay đổi.
2. Canva Developers → LogoFlow → Inside Canva → Add an intent, chọn
   intent chạy trong trình thiết kế (design editor). Inside Canva →
   Permissions: canva:design:content:read, canva:design:content:write,
   canva:asset:private:write. Inside Canva → Code upload → JavaScript bundle
   → upload app.js → Preview. Tên mục có thể thay đổi theo giao diện.
3. Mở link 161–END trong đúng tài khoản có quyền sửa. Tạo bản sao đầy đủ
   48 trang, mở app LogoFlow trong Canva ở bản sao (không chạy bản gốc).
4. Dashboard → Tải gói chèn Canva JSON. Nạp file trong app LogoFlow.
   Bấm kiểm tra số trang và tên. Không có logo duyệt ở trang nào thì
   trang đó bỏ qua, không dồn STT.
5. Nhập vùng logo theo phần trăm trang (Trái, Trên, Rộng, Cao). Giá trị
   ban đầu là ước lượng chưa đo trên bản thiết kế thật. Chèn thử một trang,
   kiểm tra bằng mắt cạnh logo FPT. Nếu sai, Undo hoặc dùng bản sao mới.
6. Khi đúng, bấm chèn toàn bộ. App upload PNG vào Canva qua SDK, đặt ảnh
   đúng tỷ lệ trong vùng, dùng all_pages, sync cuối lô. Chỉ insert layer
   mới, không xóa/sửa nội dung hiện hữu. Không chạy lại trên bản đã chèn
   sau reload; app giữ danh sách đã chạy trong phiên, không chống trùng
   vĩnh viễn. Khi sync lỗi không tự retry.

Chú ý: Source SDK và workflow build được cung cấp; chưa build được với
Canva SDK trong môi trường này và chưa chạy live trên Canva của bạn.
Không có đảm bảo Portal cho phép preview (MFA/quyền/gói). Dùng D/E nếu cần.

Docs:
- https://www.canva.dev/docs/apps/design-editing/
- https://www.canva.dev/docs/apps/creating-images/
- https://www.canva.dev/docs/apps/bundling-apps/

## D. Canva Bulk Create — dùng ngay không cần Developer Portal

Cần Canva Pro hoặc gói có Bulk Create đang hoạt động. Dashboard → XLSX
Bulk Create (ảnh trong ô). Mở bản sao thiệp mẫu một trang, thêm khung
logo cạnh FPT, chọn Apps → Bulk Create → Upload data, chọn XLSX;
liên kết customer_logo với khung ảnh, company_name với ô tên khách hàng.
Continue → Generate. Canva tạo thiết kế mới. Không dùng cách này nếu phải
giữ nguyên các 48 trang gốc với nội dung khác nhau. Ảnh được nhúng thật
vào trong ô XLSX, không phải URL hoặc ảnh nổi. Chưa kiểm thử import Canva live.

https://www.canva.com/help/bulk-create/

## E. PNG giữ nguyên ảnh thiệp gốc (không cần SDK hoặc Pro)

Trong Canva mở 161–END → Share → Download → PNG → All pages.
Nạp ZIP vào mục Xuất thiệp PNG. Chọn kiểu số trang (tên ảnh kết thúc
bằng số trang 1–48) hoặc tên ảnh kết thúc bằng STT (chấp nhận lô nhỏ).
Đối chiếu danh sách ánh xạ, chọn khu vực logo cạnh FPT bằng kéo chuột
một lần trên canvas. Xuất ZIP thành phẩm. Chỉ ảnh có logo duyệt, giữ
kích thước gốc, PNG phẳng, không sửa thiết kế Canva gốc. ZIP có mapping.csv.
Không giữ các ảnh thiệp nguồn trong checkpoint; cần nạp lại ZIP gốc
nếu Render restart. Không dùng ảnh PNG nếu cần chỉnh sửa layer gốc.

## F. Test local

```bash
python -m pip install -r requirements.txt
ALLOW_LOCAL_DEV=true python -m unittest discover -s tests -v
ALLOW_LOCAL_DEV=true uvicorn app:app --host 127.0.0.1 --port 8000
```

Không dùng ALLOW_LOCAL_DEV=true trên Internet.
Tests gồm scope 161–208, CSV/ZIP, không gọi AI API, duyệt, Canva JSON
giữ đúng trang, nhúng ảnh Excel, PNG overlay và bảo vệ basic auth.

## Checkpoint và khôi phục phiên
- Reload tab không tạo phiên mới; dashboard đọc trạng thái server.
- Trạng thái job được ghi atomically vào job.json. Nếu process restart nhưng
  ổ đĩa còn nguyên, hiển thị Phiên bị gián đoạn và cho phép tiếp tục.
- Trong lúc dashboard mở, IndexedDB trên cùng trình duyệt/origin lưu bản
  checkpoint ZIP gần nhất tự động (tối đa 15 giây giữa lần ghi, nếu có thay đổi).
  Chỉ gồm Excel, nguồn, logo và trạng thái job đã commit; không chứa password.
  Nếu server trống, dùng Khôi phục bản sao. Không tự ghi đè bản sao có nhiều
  logo/duyệt hơn. Tải checkpoint thủ công trước khi deploy hoặc đổi máy.
- Không tự chạy lại job khi server khởi động; bấm Tiếp tục để bỏ qua logo
  hợp lệ đã tạo, không thử lại lỗi trừ khi bật checkbox.
- Không đảm bảo lưu khi đóng trình duyệt, xóa dữ liệu site hoặc server
  restart trước snapshot đầu tiên. Render free có ổ đĩa tạm; chỉ disk
  persistent mới giữ file server qua redeploy/restart.

### Duyệt toàn bộ
Nút **Duyệt tất cả** thống kê toàn bộ logo sẵn sàng trong STT 161–END,
không giới hạn trang 20 dòng hoặc bộ lọc đang xem. Xác nhận sau khi kiểm
tra thương hiệu; hệ thống xác minh file và SHA-256 trước khi duyệt, bỏ qua
logo thiếu/lỗi. Checkbox trong đầu bảng vẫn chọn trang hiện tại; nút
Duyệt đã chọn giữ cách duyệt từng mục khi cần.

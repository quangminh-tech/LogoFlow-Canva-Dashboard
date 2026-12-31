# LogoFlow v1.1 — 161–END
Web app riêng tư, một quản trị viên, dùng GitHub làm kho mã và Render làm máy chủ Python. Không cần Colab hoặc Mac xử lý nặng. GitHub Pages chỉ chạy web tĩnh nên không phù hợp để giữ API key, OAuth hay chạy AI. Đây là prototype deploy-ready, chưa có tài khoản Render/GitHub/Canva thật để triển khai trực tiếp.

## Chức năng
- Nạp Excel có cột STT, Tên công ty, Tên viết tắt. Tối đa 2.000 dòng; khóa phạm vi từ STT 161 đến STT lớn nhất có thật trong Excel. Nạp nguyên danh sách 208 dòng hoặc danh sách chỉ chứa nhóm 161 trở đi. Bản mẫu 208 dòng có 48 công ty mục tiêu. Không tìm hoặc tạo thiệp đối với STT 1–160.
- Một nút Chạy tự động: Gemini tìm website theo lô 10 (không gọi lại website đã tìm), bộ tìm ảnh tải logo chính thức từ HTML, JSON-LD, lazy img, CSS, SVG nội tuyến; nếu không thấy, Chromium render website công khai và nhận diện phần tử logo. Không vượt xác thực/paywall/chặn bot.
- Tách nền phẳng bằng Python, AI rembg/u2netp khi bật, căn tỷ lệ PNG 750×300; không vẽ lại thương hiệu. Logo Shinhan cache từ thử trước được dùng lại nếu khớp đúng danh tính.
- Dashboard tiến độ, nhật ký, lọc, ảnh trước/sau, duyệt từng logo, cập nhật URL nếu nguồn sai, chạy lại riêng logo lỗi. Dừng sau request/nhóm hiện tại; không hủy API đang chạy. Một phiên duy nhất, không spam/POST lại khi kết quả mơ hồ.
- OAuth Canva PKCE server-side; tạo thiệp mới từ mẫu đã cấu hình, hoặc upload logo. Chỉ sử dụng logo đã duyệt. Không sửa 3 thiết kế gốc hoặc tự gộp 3 deck.
- Tải CSV chỉ các dòng 161–END; checkpoint ZIP giữ nguyên Excel, state, logo gốc/kết quả để không mất dữ liệu cũ. Nhập checkpoint vào instance trống để tiếp tục. Checkpoint không chứa secret/token.
- Mật khẩu HTTP Basic qua HTTPS, kiểm tra request cùng origin, khóa chạy đồng thời. Token Canva/refresh token giữ RAM, tự refresh trong phiên; restart thì đăng nhập lại. Không lưu token trong git hoặc checkpoint. Chỉ dùng cho 1 quản trị viên/tổ chức nhỏ, không phải hệ thống public đa tenant.

## Deploy từ GitHub lên Render
1. Tạo **private repository** trên GitHub. Giải nén ZIP này, upload *nội dung trong thư mục* lên repo; phải thấy Dockerfile, render.yaml, app.py ở root. Không đưa Excel khách hàng hoặc API key lên GitHub.
2. Đăng nhập https://dashboard.render.com/ rồi New > Blueprint, chọn repo (hoặc New Web Service, runtime Docker). Chọn tên service và xác nhận plan. Blueprint mặc định Free để thử, **không tự phát sinh gói trả phí**. Docker build lần đầu có thể lâu vì có Chromium và thư viện AI.
3. Thiết lập Environment Variables:
   - ADMIN_PASSWORD: mật khẩu mạnh tối thiểu 12 ký tự; tài khoản mặc định admin.
   - GEMINI_API_KEY: key thật của Minh, chỉ lưu trong Render.
   - GEMINI_MODEL: giữ mặc định hoặc thay model hỗ trợ Google Search nếu tài khoản khác.
   - CANVA_CLIENT_ID / CANVA_CLIENT_SECRET: cấu hình sau nếu chưa có.
   - PUBLIC_BASE_URL: URL HTTPS thật của Render, ví dụ https://ten-rieng.onrender.com (sau khi có service thì sửa biến này, không có dấu / ở cuối).
   - DATA_DIR=/app/data; PERSISTENT_STORAGE=false nếu chưa gắn disk.
4. Sau deploy mở URL Render và đăng nhập admin. Tải Excel; dashboard tự nhận STT từ 161 đến cuối. Chọn Test 5 để thử hoặc giữ mặc định và Chạy tự động. Không cần chọn GPU, không cần upload logo.
5. Kiểm tra ảnh gốc/kết quả; nếu logo chưa ra, tick Thử lại logo lỗi hoặc sửa nguồn chính thức. Gemini không được gọi lại nếu website đã có. Không duyệt sai thương hiệu.
6. Chạy 161–END khi đã kiểm chứng; không cần nhập số kết thúc. Google Search Grounding có thể tính phí theo truy vấn thực tế; lô 10 tiết kiệm số request nhưng không đảm bảo số truy vấn/hóa đơn.

### Free vs persistent
Render Free có bộ nhớ giới hạn, spin down và filesystem tạm thời. Không phù hợp chạy 208 logo khó cùng lúc; dùng 1 worker, thử 5 công ty, tải checkpoint và giữ dashboard mở khi xử lý. Nếu muốn chạy số lượng lớn, lựa chọn gói có đủ RAM (khuyến nghị 2GB trở lên) và persistent disk thực sự; gắn disk tại /app/data, giữ DATA_DIR đúng, đặt PERSISTENT_STORAGE=true sau khi xác nhận disk. Kiểm tra phí Render trước khi chọn gói.
Nếu mất dữ liệu do restart, nhập ZIP checkpoint vào instance trống. Nếu từng POST Canva mà chưa lưu được ID, đối chiếu Canva trước khi chạy lại. Không deploy update trong lúc đang chạy.
Docs: https://render.com/docs/free ; https://render.com/docs/disks ; https://render.com/docs/web-services

## Kết nối Canva
1. Canva Developer Portal https://www.canva.dev/ : tạo app Outside Canva REST API, OAuth PKCE, cấp scopes asset:read, asset:write, design:content:read, design:content:write.
2. Redirect URL lấy từ dashboard: https://<service>.onrender.com/oauth/canva/callback. Đặt đúng PUBLIC_BASE_URL và client id/secret trên server. Không dùng redirect localhost với web này.
3. Bấm Kết nối Canva, chủ tài khoản Canva Pro có quyền design mẫu đăng nhập và chấp thuận. Nếu app/quyền chưa đủ phải xử lý chính thức, không vượt quyền.
4. Tạo **một bản sao một trang** của mẫu thiệp sẵn, giữ logo FPT. Trong Canva editor, tạo frame ngang bên phải FPT và gắn label ảnh customer_logo; trường tên công ty company_name (Bulk Create > Labels). Copy ID hoặc URL editor https://www.canva.com/design/.../edit, không dùng shortlink canva.link.
5. Duyệt logo đã kiểm tra, chọn range 161–161, dán URL mẫu, Tạo thiệp đã duyệt. Kiểm tra mẫu thật trước khi tạo phần còn lại. Nếu chỉ upload logo, chọn chế độ riêng.
6. API tạo thiệp sử dụng Autofill. Tài khoản phải có quyền đối với mẫu và đủ điều kiện. Các thiệp mới có nhãn nhóm/STT; không ghi đè 3 thiết kế gốc. OAuth token có thể yêu cầu kết nối lại sau restart. Không dùng mã Canva OAuth helper Colab nữa.
Docs: https://www.canva.dev/docs/apps/rest-apis/autofill-guide/ ; https://www.canva.dev/docs/apps/rest-apis/reference/authentication/generate-access-token/

## Chuyển dữ liệu đang chạy ở Colab sang web
Nếu muốn giữ 5 website đã tìm ở phiên cũ, tạo một ô mới tại Colab và chạy:
```python
from google.colab import files
import zipfile
from pathlib import Path
z=Path("/content/logoflow-checkpoint.zip")
save(work,rows)
with zipfile.ZipFile(z,"w",zipfile.ZIP_DEFLATED) as out:
    for p in [work/"companies.xlsx",work/"state.json",work/"manifest.csv",*list((work/"logos").glob("**/*.png")),*list((work/"originals").glob("**/*.png"))]:
        if p.is_file(): out.write(p,str(p.relative_to(work)))
files.download(str(z))
```
Mở web trống và bấm Khôi phục ZIP. Không nạp Excel trước khi nhập checkpoint. Chọn Thử lại logo lỗi để lấy lại các logo chưa thành công; Shinhan cache dùng được nếu nhận diện đúng tên. Không gọi lại Gemini cho các row đã ghi search_done.

## Test local (không cần chạy trên Mac nếu dùng Render)
Docker:
```sh
docker build -t logoflow .
docker run --rm -p 10000:10000 -e ADMIN_PASSWORD='replace-with-strong-local-password' -e DATA_DIR=/app/data logoflow
```
Mở http://127.0.0.1:10000 (local test, không public HTTP).
Không dùng Docker nếu máy yếu; Render build trên cloud.
Test API offline: pip install requirements + httpx ; python -m unittest discover -s tests.
Prototype kiểm thử logic/synthetic HTML, logo mẫu, API giả lập, upload, checkpoint, quyền duyệt, khóa phiên. Chưa xác nhận chạy Docker/Render thật, Chromium cloud và OAuth/Gemini bằng credential thật. Kiểm tra giao diện bằng cú pháp JS và HTTP; môi trường kiểm thử không tải được Chromium CDN nên chưa có ảnh render browser thật. Nhiều website có thể timeout/bot protection, không giả logo; kiểm tra và bổ sung nguồn khi thiếu. Logo có chữ/nét mảnh cần kiểm tra sau tách nền.

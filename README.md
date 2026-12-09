# Leer Nederlands

Web app học tiếng Hà Lan: từ vựng (flashcard/quiz/gõ/ghép cặp + giọng đọc nl-NL), thư viện từ theo level/topic,
note ngữ pháp từ YouTube hoặc sách, phòng luyện nói AI, kho tài liệu + tạo đề.

## Chạy local (uvicorn, tự reload khi sửa code)
    python -m venv .venv
    .venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
    pip install -r requirements-dev.txt
    copy .env.example .env             # rồi điền GROQ_API_KEY (key tại console.groq.com); .env không bị commit
    uvicorn asgi:asgi_app --reload --reload-exclude .venv --reload-exclude data --port 5000    # http://localhost:5000

Biến môi trường: `GROQ_API_KEY` (bắt buộc cho tính năng AI), `APP_PASSWORD` (tuỳ chọn: khoá cả site bằng mật khẩu).

## Test
    python -m pytest -q        # LLM được mock, không cần key / mạng

GitHub Actions (`.github/workflows/ci.yml`) chạy test tự động mỗi lần push.

## Deploy Render
New → Blueprint (render.yaml) hoặc Web Service: build `pip install -r requirements.txt`,
start `uvicorn asgi:asgi_app --host 0.0.0.0 --port $PORT --workers 1`. Đặt env `GROQ_API_KEY`, `APP_PASSWORD`.
Chỉ dùng 1 worker: job nền (note ngữ pháp, import) được lưu trong bộ nhớ.
Free plan: ổ đĩa tạm thời → dữ liệu (SQLite) mất khi redeploy/restart. Muốn giữ: gắn Persistent Disk (gói trả phí)
mount vào `/var/data` và đặt `DATA_DIR=/var/data`.

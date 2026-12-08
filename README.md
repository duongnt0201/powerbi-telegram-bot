# Power BI Telegram Bot 🤖

---

## 🇻🇳 Tiếng Việt

**Power BI Telegram Bot** là một hệ thống tự động hóa cho phép bạn theo dõi trạng thái và ra lệnh làm mới (Refresh) các báo cáo Power BI trực tiếp qua ứng dụng Telegram.

Hệ thống tích hợp các mô hình ngôn ngữ lớn (LLM) để hiểu các câu lệnh tự nhiên (NLP) của người dùng (ví dụ: *"Refresh báo cáo doanh thu"*, *"Kiểm tra trạng thái Dashboard Marketing"*) và tự động ánh xạ thành các hành động gọi API chính xác.

### 🌟 Tính Năng Nổi Bật

1. **Hiểu Câu Lệnh Tự Nhiên (NLP Integration):** Sử dụng các API của **Gemini** hoặc **Groq** để nhận diện ý định (Intent) của người dùng từ văn bản tự nhiên, sau đó gọi các chức năng tương ứng mà không cần nhớ cú pháp câu lệnh cứng nhắc.
2. **Quản Lý Refresh Tiện Lợi:**
   - `/list [số | từ khóa]`: Hiển thị danh sách Workspace, báo cáo trong một Workspace, hoặc tìm báo cáo theo từ khóa.
   - `/id <từ khóa>`: Tra cứu mã báo cáo (report_id) theo tên.
   - `/status`: Tổng hợp tỷ lệ refresh thành công và danh sách báo cáo lỗi (đọc từ Power BI Refresh Monitor).
   - Refresh bằng tin nhắn tự nhiên, theo mã (`Refresh FIN.0.1`), theo tên (`Refresh Revenue`) hoặc dán link `app.powerbi.com`. Bot tự theo dõi và báo khi refresh xong hoặc lỗi.
3. **Phân Quyền Chi Tiết (Access Control):** Cho phép giới hạn danh sách người dùng được phép tương tác (`ALLOWED_CHAT_IDS`) và phân chia quyền truy cập báo cáo theo từng Workspace.
4. **Xác Thực Doanh Nghiệp An Toàn:** Sử dụng thư viện `msal` xác thực qua Client ID & Client Secret của Azure AD App Registration với đầy đủ chứng chỉ quyền hạn cần thiết.

### 📐 Kiến Trúc Hoạt Động (Architecture)

```mermaid
graph TD
    User[User on Telegram]
    Bot[Telegram Bot App - main.py]
    LLM[LLM: Gemini / Groq API]
    PBI_API[Power BI REST API]
    Configs[(Config - pbi_configs.py)]

    User -- Send Message --> Bot
    Bot -- Extract Intent --> LLM
    LLM -- Function-Call / Intent --> Bot
    Bot -- Search Workspace/Dataset --> Configs
    Bot -- Trigger Action --> PBI_API
    PBI_API -- Execution Result --> Bot
    Bot -- Send Notification --> User
```

### 🚀 Hướng Dẫn Khởi Chạy

#### 1. Cấu hình Biến môi trường
Tạo file `.env` từ file `.env.example` và điền đầy đủ các thông tin:
- `TELEGRAM_BOT_TOKEN`: Token lấy từ BotFather.
- `ALLOWED_CHAT_IDS`: Danh sách Chat ID được phép sử dụng bot (cách nhau bởi dấu phẩy).
- `GEMINI_API_KEY` / `GROQ_API_KEY`: API key để xử lý ngôn ngữ tự nhiên.
- `PBI_TENANT_ID`, `PBI_CLIENT_ID`, `PBI_CLIENT_SECRET`: Thông tin xác thực Azure AD.

#### 2. Cấu hình Danh sách Báo cáo
Sửa file `pbi_configs.py` để định nghĩa các Workspace và Dataset cần quản lý kèm mã `report_id` tương ứng (ví dụ: `FIN.0.1`, `MKT.0.2`...) để viết lệnh tắt nhanh.

#### 3. Chạy ứng dụng
```bash
# Cài đặt thư viện
pip install -r requirements.txt

# Khởi chạy bot
python main.py
```

---

## 🇬🇧 English

**Power BI Telegram Bot** is an automation utility that enables users to monitor and refresh Power BI reports directly via Telegram chat.

By integrating Large Language Models (LLMs) like Gemini and Groq, the bot understands natural language commands (e.g., *"Refresh revenue report"* or *"Which reports failed today?"*) and translates them into secure API calls against the Microsoft Power BI service.

### 🌟 Key Features

1. **Natural Language Understanding (NLP):** Integrates **Gemini** and **Groq** APIs to extract intent and entities from plain text, mapping chat messages to specific dataset actions.
2. **Comprehensive Command Set:**
   - `/list [number | keyword]`: Lists authorized workspaces, the reports in one workspace, or reports matching a keyword.
   - `/id <keyword>`: Looks up a report's short code (report_id) by name.
   - `/status`: Summarizes the refresh success rate and failed reports (read from Power BI Refresh Monitor).
   - Refresh through plain chat by code (`Refresh FIN.0.1`), by name (`Refresh Revenue`) or by pasting an `app.powerbi.com` link. The bot polls the refresh and reports when it completes or fails.
3. **Granular Access Control:** Restricts bot access using `ALLOWED_CHAT_IDS` and maps workspace access to prevent unauthorized users from viewing or triggering reports.
4. **Secure OAuth Authentication:** Uses Microsoft's official `msal` library to log into Azure AD App Registrations via client credentials safely.

### 🚀 Installation & Run

#### 1. Environment Configuration
Create a `.env` file from `.env.example` and provide your credentials:
- `TELEGRAM_BOT_TOKEN`: Obtained from BotFather.
- `ALLOWED_CHAT_IDS`: Comma-separated list of Telegram Chat IDs permitted to use the bot.
- `GEMINI_API_KEY` or `GROQ_API_KEY`: API keys for processing natural language intents.
- `PBI_TENANT_ID`, `PBI_CLIENT_ID`, `PBI_CLIENT_SECRET`: Active Directory App registration credentials.

#### 2. Workspace Mapping
Edit `pbi_configs.py` to structure your Workspaces, Datasets, and assign human-friendly short codes (e.g., `FIN.0.1`, `MKT.0.2`).

#### 3. Launch the Bot
```bash
# Install dependencies
pip install -r requirements.txt

# Start the application
python main.py
```

---

## 🛠️ Tech Stack & Structure

- **Core:** Python 3.9+, python-telegram-bot (v21)
- **Natural Language:** Google Generative AI (Gemini API), Groq Cloud API
- **Auth:** MSAL (Microsoft Authentication Library)
- **Config:** python-dotenv

```
powerbi-telegram-bot/
├── .gitignore
├── LICENSE                  # MIT License
├── README.md                # Bilingual documentation
├── requirements.txt         # Dependencies
├── .env.example             # Environment template
├── main.py                  # Bot main execution loop & intent handler
├── pbi_configs.py           # Workspace maps (Mocked for public safety)
└── report_id_utils.py       # Helper functions for short report codes
```

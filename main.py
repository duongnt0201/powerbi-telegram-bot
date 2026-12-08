import asyncio
import html
import json
import logging
import os
import re
import threading
import time
from urllib.parse import parse_qs, urlparse

import google.generativeai as genai
import msal
import requests
from dotenv import load_dotenv
from groq import Groq
from telegram import BotCommand, Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

from pbi_configs import PBI_WORKSPACES
from report_id_utils import is_valid_report_id


load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
PBI_TENANT_ID = os.getenv("PBI_TENANT_ID")
PBI_CLIENT_ID = os.getenv("PBI_CLIENT_ID")
PBI_CLIENT_SECRET = os.getenv("PBI_CLIENT_SECRET")

PBI_API_SCOPE = ["https://analysis.windows.net/powerbi/api/.default"]
PBI_API_TIMEOUT_SECONDS = 30
DASHBOARD_API_TIMEOUT_SECONDS = 60
TELEGRAM_MAX_MESSAGE_CHARS = 4000
GUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}$"
)


def _safe_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
        return max(0, value)
    except ValueError:
        logging.getLogger(__name__).warning("Skip invalid %s=%s, fallback=%s", name, raw, default)
        return default


STATUS_REPORT_CACHE_SECONDS = _safe_int_env("STATUS_REPORT_CACHE_SECONDS", 30)

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)
_status_report_cache = {}
_status_report_cache_lock = threading.Lock()


def _parse_allowed_ids(value: str) -> list[int]:
    ids: list[int] = []
    for raw in value.split(","):
        token = raw.strip()
        if not token:
            continue
        try:
            ids.append(int(token))
        except ValueError:
            logger.warning("Skip invalid ALLOWED_CHAT_IDS token: %s", token)
    return ids


ALLOWED_CHAT_IDS = _parse_allowed_ids(os.getenv("ALLOWED_CHAT_IDS", ""))


def _init_msal_app():
    if not (PBI_CLIENT_ID and PBI_CLIENT_SECRET and PBI_TENANT_ID):
        return None

    authority = f"https://login.microsoftonline.com/{PBI_TENANT_ID}"
    return msal.ConfidentialClientApplication(
        PBI_CLIENT_ID,
        authority=authority,
        client_credential=PBI_CLIENT_SECRET,
    )


msal_app = _init_msal_app()


def _init_groq_client():
    if not GROQ_API_KEY:
        logger.warning("⚠ Thiếu GROQ_API_KEY, sẽ dùng Gemini làm dự phòng.")
        return None
    logger.info("✅ Đã cấu hình Groq Cloud.")
    return Groq(api_key=GROQ_API_KEY)


groq_client = _init_groq_client()


def _init_gemini_model():
    if not GEMINI_API_KEY:
        return None

    genai.configure(api_key=GEMINI_API_KEY)
    try:
        models = [m.name for m in genai.list_models() if "generateContent" in m.supported_generation_methods]
        priority = [
            "models/gemini-2.0-flash",
            "models/gemini-1.5-flash",
            "models/gemini-1.5-pro",
            "models/gemini-pro",
        ]
        selected = next((candidate for candidate in priority if candidate in models), models[0] if models else "gemini-pro")
        logger.info("✅ Đã cấu hình Gemini: %s", selected)
        return genai.GenerativeModel(selected)
    except Exception as exc:
        logger.warning("⚠ Lỗi Gemini init: %s", exc)
        return None


model = _init_gemini_model()


def is_super_admin(user_id: int, chat_id: int) -> bool:
    return bool(ALLOWED_CHAT_IDS) and (user_id in ALLOWED_CHAT_IDS or chat_id in ALLOWED_CHAT_IDS)


def has_workspace_access(user_id: int, chat_id: int) -> bool:
    for ws in PBI_WORKSPACES:
        allowed = ws.get("allowed_users", [])
        if user_id in allowed or chat_id in allowed:
            return True
    return False


def is_authorized_actor(user_id: int, chat_id: int) -> bool:
    return is_super_admin(user_id, chat_id) or has_workspace_access(user_id, chat_id)


def get_visible_workspaces(user_id: int, chat_id: int) -> list[dict]:
    if is_super_admin(user_id, chat_id):
        return PBI_WORKSPACES

    visible = []
    for ws in PBI_WORKSPACES:
        allowed = ws.get("allowed_users", [])
        if user_id in allowed or chat_id in allowed:
            visible.append(ws)
    return visible


def _normalize_report_id(value: str) -> str:
    return str(value or "").strip().upper()


def _format_dataset_label(ds: dict) -> str:
    ds_name = html.escape(ds.get("name", "Không rõ"))
    report_id = _normalize_report_id(ds.get("report_id"))
    if report_id:
        return f"[{html.escape(report_id)}] {ds_name}"
    return ds_name


def find_dataset_by_report_id(report_id: str, visible_workspaces: list[dict]):
    target_id = _normalize_report_id(report_id)
    if not target_id:
        return None

    for ws in visible_workspaces:
        ws_id = ws.get("workspace_id")
        ws_name = ws.get("workspace_name", "Không rõ")
        for ds in ws.get("datasets", []):
            ds_report_id = _normalize_report_id(ds.get("report_id"))
            if ds_report_id == target_id:
                return ws_id, ws_name, ds.get("id"), ds.get("name", "Không rõ"), ds_report_id
    return None


def _is_guid(value: str) -> bool:
    return bool(GUID_PATTERN.match(str(value or "").strip()))


def _extract_powerbi_link_ids(value: str):
    raw = str(value or "").strip()
    if not raw:
        return None

    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None

    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host != "app.powerbi.com":
        return None

    path_parts = [part for part in parsed.path.split("/") if part]
    path_group_id = ""
    path_report_id = ""
    for idx, part in enumerate(path_parts[:-1]):
        key = part.lower()
        next_part = path_parts[idx + 1]
        if key == "groups":
            path_group_id = next_part
        elif key == "reports":
            path_report_id = next_part

    params = parse_qs(parsed.query)
    query_group_id = (params.get("groupId") or params.get("groupid") or [""])[0]
    query_report_id = (params.get("reportId") or params.get("reportid") or [""])[0]

    group_id = query_group_id or path_group_id
    report_id = query_report_id or path_report_id
    if not (_is_guid(group_id) and _is_guid(report_id)):
        return None

    return group_id, report_id


def resolve_dataset_by_report_link(report_link: str, visible_workspaces: list[dict]):
    link_ids = _extract_powerbi_link_ids(report_link)
    if not link_ids:
        return None, None

    group_id, report_id = link_ids
    target_workspace = next((ws for ws in visible_workspaces if ws.get("workspace_id") == group_id), None)
    if not target_workspace:
        return None, "❌ Link báo cáo này thuộc Workspace sếp không có quyền truy cập."

    if not msal_app:
        return None, "❌ Ứng dụng chưa được cấu hình Power BI Client ID/Secret (MSAL_APP)."

    token_result = msal_app.acquire_token_for_client(scopes=PBI_API_SCOPE)
    if "access_token" not in token_result:
        return None, f"❌ Lỗi Auth: {token_result.get('error_description')}"

    url = f"https://api.powerbi.com/v1.0/myorg/groups/{group_id}/reports/{report_id}"
    headers = {"Authorization": f"Bearer {token_result['access_token']}"}
    response = requests.get(url, headers=headers, timeout=PBI_API_TIMEOUT_SECONDS)

    if response.status_code == 404:
        return None, "❌ Không tìm thấy report từ link này trên Power BI."
    if response.status_code != 200:
        return None, f"❌ Lỗi Power BI API [{response.status_code}]: {response.text}"

    report_payload = response.json()
    dataset_id = str(report_payload.get("datasetId") or "").strip()
    if not dataset_id:
        return None, "❌ Link report hợp lệ nhưng Power BI không trả về datasetId để refresh."

    for ds in target_workspace.get("datasets", []):
        if ds.get("id") == dataset_id:
            ws_name = target_workspace.get("workspace_name", "Không rõ")
            ds_name = ds.get("name", report_payload.get("name", "Không rõ"))
            return (group_id, ws_name, dataset_id, ds_name), None

    return None, "❌ Report từ link chưa có trong danh sách cấu hình refresh. Sếp báo admin sync cấu hình nhé!"


def execute_pbi_refresh(ws_id: str, ws_name: str, ds_id: str, ds_name: str) -> tuple[str, bool]:
    if not msal_app:
        return "❌ Ứng dụng chưa được cấu hình Power BI Client ID/Secret (MSAL_APP).", False

    try:
        token_result = msal_app.acquire_token_for_client(scopes=PBI_API_SCOPE)
        if "access_token" not in token_result:
            return f"❌ Lỗi Auth: {token_result.get('error_description')}", False

        url = f"https://api.powerbi.com/v1.0/myorg/groups/{ws_id}/datasets/{ds_id}/refreshes"
        headers = {
            "Authorization": f"Bearer {token_result['access_token']}",
            "Content-Type": "application/json",
        }
        response = requests.post(url, headers=headers, timeout=PBI_API_TIMEOUT_SECONDS)

        if response.status_code == 202:
            return f"✅ Đã gửi lệnh Refresh cho '{ds_name}' (Workspace: {ws_name})!", True
        if response.status_code == 409:
            return f"⚠️ Báo cáo '{ds_name}' đang trong quá trình refresh rồi sếp ạ. Sếp đợi vài phút rồi thử lại nhé!", False

        return f"❌ Lỗi Power BI API [{response.status_code}]: {response.text}", False
    except Exception as exc:
        return f"❌ Lỗi: {exc}", False


async def poll_refresh_status(bot, chat_id: int, ws_id: str, ds_id: str, ds_name: str) -> None:
    max_retries = 30
    await asyncio.sleep(60)

    for _ in range(max_retries):
        try:
            if not msal_app:
                return

            result = msal_app.acquire_token_for_client(scopes=PBI_API_SCOPE)
            if "access_token" in result:
                url = f"https://api.powerbi.com/v1.0/myorg/groups/{ws_id}/datasets/{ds_id}/refreshes?$top=1"
                headers = {"Authorization": f"Bearer {result['access_token']}"}
                response = await asyncio.to_thread(
                    requests.get,
                    url,
                    headers=headers,
                    timeout=PBI_API_TIMEOUT_SECONDS,
                )

                if response.status_code == 200:
                    history = response.json().get("value", [])
                    if history:
                        latest_status = history[0].get("status")
                        if latest_status == "Completed":
                            await bot.send_message(
                                chat_id=chat_id,
                                text=f"✅ <b>[THÀNH CÔNG]</b> Báo cáo <b>{ds_name}</b> đã được Power BI làm mới dữ liệu xong!",
                                parse_mode="HTML",
                            )
                            return
                        if latest_status == "Failed":
                            await bot.send_message(
                                chat_id=chat_id,
                                text=f"❌ <b>[THẤT BẠI]</b> Quá trình làm mới báo cáo <b>{ds_name}</b> gặp lỗi trên hệ thống Power BI.",
                                parse_mode="HTML",
                            )
                            return
        except Exception as exc:
            logger.error("Lỗi khi check status báo cáo %s: %s", ds_name, exc)

        await asyncio.sleep(60)

    try:
        await bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ <b>[CHẬM]</b> Quá trình làm mới báo cáo <b>{ds_name}</b> đang vượt quá 30 phút. Bot xin phép ngừng theo dõi hệ thống, sếp kiểm tra thủ công nhé!",
            parse_mode="HTML",
        )
    except Exception:
        pass


async def refresh_powerbi_dataset(report_name: str = "", report_id: str = "", **kwargs) -> str:
    chat_id = kwargs.get("chat_id")
    user_id = kwargs.get("user_id")
    bot = kwargs.get("bot")

    visible_workspaces = get_visible_workspaces(user_id, chat_id)
    raw_report_id = str(report_id or "").strip()
    requested_report_id = _normalize_report_id(raw_report_id)
    normalized_report_name = str(report_name or "").strip()

    report_link_candidate = normalized_report_name or raw_report_id
    if report_link_candidate:
        link_target, link_error = await asyncio.to_thread(
            resolve_dataset_by_report_link,
            report_link_candidate,
            visible_workspaces,
        )
        if link_error:
            return link_error
        if link_target:
            logger.info("🔗 AI nhận diện link report, đang refresh theo link.")
            msg, is_success = await asyncio.to_thread(execute_pbi_refresh, *link_target)
            if is_success and chat_id and bot:
                asyncio.create_task(poll_refresh_status(bot, chat_id, link_target[0], link_target[2], link_target[3]))
            return msg

    if not requested_report_id and is_valid_report_id(normalized_report_name):
        requested_report_id = _normalize_report_id(normalized_report_name)

    if requested_report_id:
        logger.info("🔍 AI đang tìm báo cáo theo report_id: '%s'", requested_report_id)
        target = find_dataset_by_report_id(requested_report_id, visible_workspaces)
        if not target:
            return f"❌ Không tìm thấy báo cáo có report_id '{requested_report_id}'. Sếp check lại nhé!"

        ws_id, ws_name, ds_id, ds_name, _ = target
        msg, is_success = await asyncio.to_thread(execute_pbi_refresh, ws_id, ws_name, ds_id, ds_name)
        if is_success and chat_id and bot:
            asyncio.create_task(poll_refresh_status(bot, chat_id, ws_id, ds_id, ds_name))
        return msg

    if not normalized_report_name:
        return "❌ Sếp cần nhập tên báo cáo hoặc report_id để refresh."

    logger.info("🔍 AI đang tìm báo cáo cho từ khóa: '%s'", normalized_report_name)

    matches = []
    report_name_lower = normalized_report_name.lower()

    for ws in visible_workspaces:
        ws_id = ws["workspace_id"]
        ws_name = ws["workspace_name"]

        for ds in ws.get("datasets", []):
            ds_name = ds["name"]
            ds_name_lower = ds_name.lower()

            if report_name_lower == ds_name_lower:
                logger.info("🎯 Khớp chính xác báo cáo: %s", ds_name)
                msg, is_success = await asyncio.to_thread(execute_pbi_refresh, ws_id, ws_name, ds["id"], ds_name)
                if is_success and chat_id and bot:
                    asyncio.create_task(poll_refresh_status(bot, chat_id, ws_id, ds["id"], ds_name))
                return msg

            if report_name_lower in ds_name_lower:
                matches.append((ws_id, ws_name, ds["id"], ds_name))

    if not matches:
        return f"❌ Không tìm thấy báo cáo nào liên quan đến '{normalized_report_name}'. Sếp check lại danh sách nhé!"

    target = sorted(matches, key=lambda item: len(item[3]))[0]
    logger.info("💡 Chọn báo cáo khớp tốt nhất: %s", target[3])
    msg, is_success = await asyncio.to_thread(execute_pbi_refresh, *target)
    if is_success and chat_id and bot:
        asyncio.create_task(poll_refresh_status(bot, chat_id, target[0], target[2], target[3]))
    return msg


def list_powerbi_resources(keyword: str = None, **kwargs) -> str:
    user_id = kwargs.get("user_id")
    chat_id = kwargs.get("chat_id")

    visible_workspaces = get_visible_workspaces(user_id, chat_id)
    if not visible_workspaces:
        return "❌ Sếp chưa được cấp quyền truy cập báo cáo nào trên hệ thống. Sếp báo admin cấp quyền nhé!"

    if not keyword:
        report = "📂 <b>DANH SÁCH WORKSPACES:</b>\n\n"
        for index, ws in enumerate(visible_workspaces, 1):
            name = html.escape(ws.get("workspace_name", "Không rõ"))
            report += f"<b>{index}.</b> {name}\n"
        report += "\n💡 <i>Gõ <code>/list [số]</code> để xem báo cáo trong Workspace đó.\nHoặc gõ <code>/list [tên]</code> để tìm kiếm nhanh.</i>"
        return report

    if keyword.isdigit():
        idx = int(keyword) - 1
        if 0 <= idx < len(visible_workspaces):
            ws = visible_workspaces[idx]
            ws_name = html.escape(ws.get("workspace_name", "Không rõ"))
            report = f"📊 <b>BÁO CÁO TRONG WS:</b> {ws_name}\n\n"
            datasets = ws.get("datasets", [])
            if not datasets:
                report += "   (Trống dataset)\n"
            else:
                for ds in datasets:
                    report += f"   🔹 {_format_dataset_label(ds)}\n"
            return report

        return f"❌ Số thứ tự Workspace <code>{keyword}</code> không tồn tại (Hiện có {len(visible_workspaces)} WS)."

    keyword_low = keyword.lower()
    found = []

    for ws in visible_workspaces:
        ws_name = ws.get("workspace_name", "Không rõ")
        if keyword_low in ws_name.lower():
            found.append(f"📁 <b>WS:</b> {html.escape(ws_name)}")

        for ds in ws.get("datasets", []):
            ds_name = ds.get("name", "Không rõ")
            if keyword_low in ds_name.lower():
                found.append(f"   🔹 {_format_dataset_label(ds)} (<i>{html.escape(ws_name)}</i>)")

    if found:
        report = f"🔍 <b>KẾT QUẢ TÌM KIẾM '{html.escape(keyword)}':</b>\n\n"
        report += "\n".join(found[:50])
        if len(found) > 50:
            report += f"\n\n... (và {len(found) - 50} kết quả khác)"
        return report

    return f"❌ Không tìm thấy báo cáo nào liên quan đến '{html.escape(keyword)}'. Sếp check lại nhé!"


def lookup_report_ids(keyword: str = None, **kwargs) -> str:
    user_id = kwargs.get("user_id")
    chat_id = kwargs.get("chat_id")

    visible_workspaces = get_visible_workspaces(user_id, chat_id)
    if not visible_workspaces:
        return "❌ Sếp chưa được cấp quyền truy cập báo cáo nào trên hệ thống."

    clean_keyword = str(keyword or "").strip()
    if not clean_keyword:
        return "ℹ️ Cú pháp: <code>/id &lt;từ khóa&gt;</code> (ví dụ: <code>/id revenue</code>)."

    keyword_low = clean_keyword.lower()
    found = []

    for ws in visible_workspaces:
        ws_name = ws.get("workspace_name", "Không rõ")
        for ds in ws.get("datasets", []):
            ds_name = ds.get("name", "")
            report_id = _normalize_report_id(ds.get("report_id"))
            if keyword_low in ds_name.lower() or (report_id and keyword_low in report_id.lower()):
                found.append((report_id, ds_name or "Không rõ", ws_name))

    if not found:
        return f"❌ Không tìm thấy report_id nào cho từ khóa '{html.escape(clean_keyword)}'."

    lines = [f"🆔 <b>KẾT QUẢ REPORT ID '{html.escape(clean_keyword)}':</b>", ""]
    for index, (report_id, ds_name, ws_name) in enumerate(found[:50], 1):
        safe_ds_name = html.escape(ds_name)
        safe_ws_name = html.escape(ws_name)
        if report_id:
            lines.append(f"{index}. <code>{html.escape(report_id)}</code> - {safe_ds_name} (<i>{safe_ws_name}</i>)")
        else:
            lines.append(f"{index}. <i>Chưa có report_id</i> - {safe_ds_name} (<i>{safe_ws_name}</i>)")

    if len(found) > 50:
        lines.append("")
        lines.append(f"... (và {len(found) - 50} kết quả khác)")

    return "\n".join(lines)


def get_dashboard_status(**kwargs) -> str:
    user_id = kwargs.get("user_id")
    chat_id = kwargs.get("chat_id")

    visible_workspaces = get_visible_workspaces(user_id, chat_id)
    if not visible_workspaces:
        return "❌ Sếp chưa được cấp quyền truy cập báo cáo nào trên hệ thống."

    visible_ws_ids = {ws["workspace_id"] for ws in visible_workspaces}

    try:
        response = requests.get("http://127.0.0.1:5555/api/status", timeout=DASHBOARD_API_TIMEOUT_SECONDS)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        return f"❌ Không thể kết nối tới Dashboard (localhost). Lỗi: {exc}"

    all_datasets = data.get("datasets", [])
    filtered_datasets = [ds for ds in all_datasets if ds.get("workspace_id") in visible_ws_ids]

    if not filtered_datasets:
        return "ℹ️ Không có dữ liệu lịch sử nào cho các Workspace sếp quản lý."

    total = len(filtered_datasets)
    success = sum(1 for ds in filtered_datasets if ds.get("latest") and ds["latest"].get("status") == "Completed")
    failed = sum(1 for ds in filtered_datasets if ds.get("latest") and ds["latest"].get("status") == "Failed")
    in_progress = sum(
        1
        for ds in filtered_datasets
        if ds.get("latest") and ds["latest"].get("status") not in ["Completed", "Failed", "Cancelled", "Unknown"]
    )

    rate = round((success / total) * 100, 1) if total > 0 else 0

    report = "📊 <b>TÌNH HÌNH LÀM MỚI BÁO CÁO</b>\n"
    report += f"🔹 Tổng số báo cáo quản lý: {total}\n"
    report += f"✅ Thành công: {success} ({rate}%)\n"
    report += f"⏳ Đang chạy: {in_progress}\n"
    report += f"❌ Thất bại: {failed}\n\n"

    if failed > 0:
        report += "🚨 <b>BÁO CÁO LỖI (FAILED):</b>\n"
        index = 1
        for ds in filtered_datasets:
            latest = ds.get("latest")
            if latest and latest.get("status") == "Failed":
                ds_name = html.escape(ds.get("dataset_name", "Không rõ"))
                ws_name = html.escape(ds.get("workspace_name", "Không rõ"))
                err = html.escape(str(latest.get("error") or "Lý do không rõ"))
                report += f"{index}. <b>{ds_name}</b> (<i>{ws_name}</i>)\n"
                report += f"   <i>Lỗi: {err}</i>\n"
                index += 1

    return report


def _workspace_scope_key(user_id: int, chat_id: int) -> tuple[str, ...]:
    visible_workspaces = get_visible_workspaces(user_id, chat_id)
    return tuple(sorted(ws.get("workspace_id") for ws in visible_workspaces if ws.get("workspace_id")))


def get_dashboard_status_cached(**kwargs) -> str:
    user_id = kwargs.get("user_id")
    chat_id = kwargs.get("chat_id")
    cache_key = _workspace_scope_key(user_id, chat_id)
    now_mono = time.monotonic()

    if STATUS_REPORT_CACHE_SECONDS > 0:
        with _status_report_cache_lock:
            cached = _status_report_cache.get(cache_key)
            if cached and now_mono < cached["expire_at"]:
                return cached["report"]

    report = get_dashboard_status(user_id=user_id, chat_id=chat_id)
    if STATUS_REPORT_CACHE_SECONDS > 0 and not report.startswith("❌ Không thể kết nối tới Dashboard"):
        with _status_report_cache_lock:
            _status_report_cache[cache_key] = {
                "report": report,
                "expire_at": now_mono + STATUS_REPORT_CACHE_SECONDS,
            }
    return report


GROQ_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_powerbi_resources",
            "description": "Liệt kê danh sách Workspace hoặc tìm kiếm báo cáo Power BI.",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "Số thứ tự Workspace hoặc từ khóa tìm kiếm (để trống để xem danh sách WS)",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "refresh_powerbi_dataset",
            "description": "Refresh một báo cáo Power BI theo report_id, theo tên gợi nhớ, hoặc theo link app.powerbi.com.",
            "parameters": {
                "type": "object",
                "properties": {
                    "report_name": {"type": "string", "description": "Tên báo cáo hoặc link app.powerbi.com sếp muốn refresh"},
                    "report_id": {"type": "string", "description": "ID ổn định của báo cáo, ví dụ FIN.0.1"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_dashboard_status",
            "description": "Lấy trạng thái tổng quan tỷ lệ thành công và các báo cáo đang chạy hoặc chạy lỗi realtime từ Dashboard.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


async def _reply_html_safely(message, text: str) -> None:
    try:
        await message.reply_text(text, parse_mode="HTML")
    except Exception:
        await message.reply_text(html.escape(str(text)))


async def _reply_chunked_html(message, text: str) -> None:
    def _split_long_line(line: str):
        if len(line) <= TELEGRAM_MAX_MESSAGE_CHARS:
            return [line]
        chunks = []
        start = 0
        while start < len(line):
            end = start + TELEGRAM_MAX_MESSAGE_CHARS
            chunks.append(line[start:end])
            start = end
        return chunks

    lines = str(text).split("\n")
    chunk_lines = []
    chunk_len = 0

    for line in lines:
        for part in _split_long_line(line):
            if chunk_len + len(part) + 1 > TELEGRAM_MAX_MESSAGE_CHARS:
                if chunk_lines:
                    await _reply_html_safely(message, "\n".join(chunk_lines))
                chunk_lines = [part]
                chunk_len = len(part)
            else:
                chunk_lines.append(part)
                chunk_len += len(part) + 1

    if chunk_lines:
        await _reply_html_safely(message, "\n".join(chunk_lines))


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id

    if not is_authorized_actor(user_id, chat_id):
        await update.message.reply_text("❌ Bạn không có quyền sử dụng bot này.")
        return

    try:
        logger.info("📩 Lệnh /status từ user_id: %s", user_id)
        await context.bot.send_chat_action(chat_id=chat_id, action="typing")
        response = await asyncio.to_thread(get_dashboard_status_cached, user_id=user_id, chat_id=chat_id)
        await _reply_chunked_html(update.message, response)
    except Exception as exc:
        logger.error("❌ Lỗi thực thi /status: %s", exc, exc_info=True)
        await update.message.reply_text(f"⚠ Lỗi hệ thống: {exc}")


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    logger.info("📩 Lệnh /list từ user_id: %s trong chat_id: %s", user_id, chat_id)

    if not is_authorized_actor(user_id, chat_id):
        logger.warning("🚫 Truy cập bị từ chối cho user_id: %s (chat_id: %s)", user_id, chat_id)
        await update.message.reply_text(
            f"❌ User/Group ID ({user_id}/{chat_id}) không có quyền sử dụng bot này. Sếp liên hệ admin nhé!"
        )
        return

    try:
        keyword = " ".join(context.args) if context.args else None
        logger.info("🔎 Keyword: %s", keyword)
        response = list_powerbi_resources(keyword, user_id=user_id, chat_id=chat_id)

        await _reply_chunked_html(update.message, response)

        logger.info("✅ Đã gửi phản hồi /list.")
    except Exception as exc:
        logger.error("❌ Lỗi thực thi /list: %s", exc, exc_info=True)
        await update.message.reply_text(f"⚠ Lỗi hệ thống: {exc}")


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    logger.info("📩 Lệnh /id từ user_id: %s trong chat_id: %s", user_id, chat_id)

    if not is_authorized_actor(user_id, chat_id):
        await update.message.reply_text("❌ Bạn không có quyền sử dụng bot này.")
        return

    try:
        keyword = " ".join(context.args) if context.args else None
        response = lookup_report_ids(keyword, user_id=user_id, chat_id=chat_id)
        await _reply_chunked_html(update.message, response)
    except Exception as exc:
        logger.error("❌ Lỗi thực thi /id: %s", exc, exc_info=True)
        await update.message.reply_text(f"⚠ Lỗi hệ thống: {exc}")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not is_authorized_actor(user_id, chat_id):
        return

    user_text = update.message.text
    await context.bot.send_chat_action(chat_id=chat_id, action="typing")

    try:
        if groq_client:
            sys_prompt = (
                "Bạn là trợ lý ảo BI. NHIỆM VỤ BẮT BUỘC: Bạn PHẢI tự mình KÍCH HOẠT FUNCTIONS (TOOLS) để lấy dữ liệu, "
                "TUYỆT ĐỐI KHÔNG hướng dẫn hay yêu cầu người dùng tự gọi tên tool.\n"
                "- Nếu sếp muốn xem danh sách báo cáo -> BẠN PHẢI CHẠY TOOL `list_powerbi_resources`.\n"
                "- Nếu sếp muốn làm mới (refresh) báo cáo -> BẠN PHẢI CHẠY TOOL `refresh_powerbi_dataset`.\n"
                "- Nếu sếp hỏi tình hình, tiến độ, báo cáo nào lỗi, tỷ lệ thành công... -> "
                "BẠN PHẢI CHẠY TOOL `get_dashboard_status` để tổng hợp số liệu.\n"
                "SAU KHI TOOL TRẢ VỀ DỮ LIỆU, bạn mới được tóm tắt lại cho sếp ngắn gọn, súc tích."
            )
            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_text},
            ]

            response = await asyncio.to_thread(
                groq_client.chat.completions.create,
                model="llama-3.3-70b-versatile",
                messages=messages,
                tools=GROQ_TOOLS,
                tool_choice="auto",
            )
            response_message = response.choices[0].message
            tool_calls = response_message.tool_calls

            if tool_calls:
                messages.append(response_message)
                for tool_call in tool_calls:
                    func_name = tool_call.function.name
                    func_args = json.loads(tool_call.function.arguments or "{}")

                    func_args["user_id"] = user_id
                    func_args["chat_id"] = chat_id

                    if func_name == "list_powerbi_resources":
                        result = list_powerbi_resources(**func_args)
                    elif func_name == "refresh_powerbi_dataset":
                        result = await refresh_powerbi_dataset(bot=context.bot, **func_args)
                    elif func_name == "get_dashboard_status":
                        result = await asyncio.to_thread(get_dashboard_status_cached, **func_args)
                    else:
                        result = "Error: Tool not found."

                    messages.append(
                        {
                            "tool_call_id": tool_call.id,
                            "role": "tool",
                            "name": func_name,
                            "content": str(result),
                        }
                    )

                final_response = await asyncio.to_thread(
                    groq_client.chat.completions.create,
                    model="llama-3.3-70b-versatile",
                    messages=messages,
                )
                answer = final_response.choices[0].message.content
            else:
                answer = response_message.content

        elif model:
            chat = model.start_chat()
            gemini_prompt = (
                f"Sếp hỏi: {user_text}\n\n"
                "Lưu ý: BẠN PHẢI TỰ CHẠY TOOLS BẰNG FUNCTION CALLING ĐỂ LẤY DATA: "
                "- Xem danh sách -> chạy `list_powerbi_resources`\n"
                "- Refresh -> chạy `refresh_powerbi_dataset`\n"
                "- Kiểm tra tình hình, tỷ lệ thành công, báo cáo lỗi -> chạy `get_dashboard_status`.\n"
                "TUYỆT ĐỐI KHÔNG BẢO NGƯỜI DÙNG TỰ GÕ LỆNH CHẠY TOOL."
            )
            response = await asyncio.to_thread(
                chat.send_message,
                gemini_prompt,
                tools=[list_powerbi_resources, refresh_powerbi_dataset, get_dashboard_status],
            )

            answer = None
            for part in response.parts:
                if not part.function_call:
                    continue

                func_name = part.function_call.name
                func_args = dict(part.function_call.args)
                func_args["user_id"] = user_id
                func_args["chat_id"] = chat_id

                if func_name == "list_powerbi_resources":
                    result = list_powerbi_resources(**func_args)
                elif func_name == "refresh_powerbi_dataset":
                    result = await refresh_powerbi_dataset(bot=context.bot, **func_args)
                elif func_name == "get_dashboard_status":
                    result = await asyncio.to_thread(get_dashboard_status_cached, **func_args)
                else:
                    result = "Lỗi"

                final_response = await asyncio.to_thread(
                    chat.send_message,
                    [{"function_response": {"name": func_name, "response": {"result": result}}}]
                )
                answer = final_response.text
                break

            if answer is None:
                answer = response.text

        else:
            answer = "❌ Không có AI engine nào hoạt động. Kiểm tra .env sếp ơi!"

        await _reply_html_safely(update.message, answer)
    except Exception as exc:
        logger.error("Lỗi AI: %s", exc)
        await update.message.reply_text(f"⚠ Lỗi: {exc}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not is_authorized_actor(user_id, chat_id):
        return

    engine_name = "Groq (Llama 3.3)" if GROQ_API_KEY else "Gemini"
    msg = (
        f"👋 Chào sếp, Gà AI (<b>{engine_name}</b>) chuyên gia Power BI đã sẵn sàng!\n\n"
        "⚡ <b>Hỗ trợ các lệnh:</b>\n"
        "/list - Xem danh sách báo cáo sếp đang quản lý.\n"
        "/id - Tra cứu report_id theo từ khóa.\n"
        "/status - Xem trạng thái refresh PowerBI hiện tại.\n"
        "/start - Khởi động lại bot.\n\n"
        "💡 <i>Ví dụ chat: 'Refresh Revenue', 'Refresh FIN.0.1', '/id marketing'</i>"
    )
    await _reply_html_safely(update.message, msg)


async def post_init(application):
    commands = [
        BotCommand("start", "Khởi động bot"),
        BotCommand("list", "Xem danh sách báo cáo"),
        BotCommand("id", "Tra cứu report_id"),
        BotCommand("status", "Kiểm tra lỗi refresh realtime"),
    ]
    await application.bot.set_my_commands(commands)
    logger.info("✅ Đã đăng ký Menu lệnh cố định.")


def main():
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_message))
    logger.info("🚀 BI Bot (Power BI Focus) is running...")
    app.run_polling()


if __name__ == "__main__":
    main()

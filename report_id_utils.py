import re
import unicodedata


SIMPLE_REPORT_ID_PATTERN = re.compile(r"^[A-Z0-9]+(?:\.[A-Z0-9]+)+\.[0-9]+$")
LEGACY_REPORT_ID_PATTERN = re.compile(r"^RPT-[A-Z0-9]{3,5}-[A-F0-9]{6}$")


def _ascii_upper(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).upper()


def _workspace_prefix(workspace_name: str) -> str:
    ascii_name = _ascii_upper(workspace_name)
    first_token = ascii_name.split(" ", 1)[0] if ascii_name else ""
    if ".BC" in first_token:
        first_token = first_token.split(".BC", 1)[0]

    parts = [re.sub(r"[^A-Z0-9]", "", part) for part in first_token.split(".")]
    parts = [part for part in parts if part]
    if parts:
        if len(parts) == 1:
            parts.append("0")
        return ".".join(parts)

    fallback_tokens = re.findall(r"[A-Z0-9]+", ascii_name)
    if fallback_tokens:
        return f"{fallback_tokens[0]}.0"

    return "WS.0"


def generate_report_id(
    workspace_name: str,
    workspace_id: str,
    dataset_id: str,
    sequence_index: int = 1,
) -> str:
    _ = workspace_id, dataset_id  # Keep signature compatible with existing call sites.
    ws_prefix = _workspace_prefix(workspace_name)
    idx = int(sequence_index) if isinstance(sequence_index, int) and sequence_index > 0 else 1
    return f"{ws_prefix}.{idx}"


def is_valid_report_id(value: str) -> bool:
    if not isinstance(value, str):
        return False
    return SIMPLE_REPORT_ID_PATTERN.match(value) is not None or LEGACY_REPORT_ID_PATTERN.match(value) is not None

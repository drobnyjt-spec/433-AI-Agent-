import os
import re
from datetime import datetime
import pandas as pd

# Read-only source files (agent has NO authority to modify or overwrite these)
MASTER_CSV = "data/production_master_data.csv"
SCHEDULE_CSV = "data/weekly_production_schedule.csv"
PROTECTED_FILES = {
    os.path.realpath(MASTER_CSV),
    os.path.realpath(SCHEDULE_CSV),
}

# Independent output directory and approval audit log
OUTPUT_DIR = "outputs"
APPROVAL_LOG_CSV = os.path.join(OUTPUT_DIR, "approval_log.csv")
MAX_RETRIES = 5


def ensure_output_dir():
    os.makedirs(OUTPUT_DIR, exist_ok=True)


def safe_write_csv(df: pd.DataFrame, target_path: str) -> str:
    """
    Guardrail: Enforces read-only protection on data sources and ensures all
    created CSVs are independent files inside outputs/.
    """
    ensure_output_dir()
    resolved_target = os.path.realpath(target_path)

    if resolved_target in PROTECTED_FILES:
        raise PermissionError(
            f"GUARDRAIL BLOCKED: Cannot overwrite read-only source file '{target_path}'."
        )

    output_root = os.path.realpath(OUTPUT_DIR)
    if not resolved_target.startswith(output_root + os.sep):
        raise PermissionError(
            f"GUARDRAIL BLOCKED: Output CSVs must be saved inside '{OUTPUT_DIR}/'."
        )

    df.to_csv(target_path, index=False)
    return target_path


def load_data_bank() -> dict:
    """Read-only loader that extracts exact valid entities and schedule dates from the data bank."""
    master_df = pd.read_csv(MASTER_CSV)
    sched_df = pd.read_csv(SCHEDULE_CSV)

    # Exact machine_id -> station_name mapping from master CSV
    machine_map = (
        master_df[["machine_id", "station_name"]]
        .drop_duplicates()
        .set_index("machine_id")["station_name"]
        .to_dict()
    )

    # Map weekday names (e.g., 'monday') -> actual scheduled_date in the current weekly file
    day_to_date = (
        sched_df[["day_of_week", "scheduled_date"]]
        .drop_duplicates()
        .assign(day_lower=lambda d: d["day_of_week"].str.lower())
        .set_index("day_lower")["scheduled_date"]
        .to_dict()
    )

    valid_dates = sorted(sched_df["scheduled_date"].unique().tolist())

    return {
        "machine_ids": set(machine_map.keys()),
        "machine_map": machine_map,
        "station_to_id": {v.lower(): k for k, v in machine_map.items()},
        "day_to_date": day_to_date,
        "default_date": valid_dates[0] if valid_dates else "2026-12-07",
        "valid_dates": valid_dates,
    }


def validate_machine_against_databank(text: str, data_bank: dict) -> str | None:
    """
    Guardrail: Strictly matches machine_id or exact station_name against the data bank.
    Returns None if any referenced machine does not directly exist in production_master_data.csv.
    """
    lower_text = text.lower()

    # 1. If user typed an explicit MCH-XX code, it MUST exist in the data bank
    explicit_code = re.search(r"\bmch-\d+\b", lower_text)
    if explicit_code:
        candidate_id = explicit_code.group(0).upper()
        return candidate_id if candidate_id in data_bank["machine_ids"] else None

    # 2. Otherwise check exact station_name match from production_master_data.csv
    for station_lower, mid in data_bank["station_to_id"].items():
        if station_lower in lower_text:
            return mid

    return None


def parse_flexible_datetime(text: str, data_bank: dict) -> tuple[str, str, list[str]]:
    """
    Guardrail: Accepts multiple date and time formats and makes documented
    assumptions if date or time is omitted.
    Returns: (date_str 'YYYY-MM-DD', time_str 'HH:MM', list_of_assumptions)
    """
    lower_text = text.lower()
    assumptions = []
    default_year = int(data_bank["default_date"].split("-")[0])

    # --- 1. Parse Date (multiple formats) ---
    date_str = None

    # Format A: YYYY-MM-DD (e.g., 2026-12-07)
    m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", lower_text)
    if m_iso:
        try:
            date_str = datetime.strptime(m_iso.group(1), "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            pass

    # Format B: MM/DD/YYYY or MM-DD-YYYY or MM/DD (e.g., 12/07/2026 or 12/7)
    if not date_str:
        m_us = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", lower_text)
        if m_us:
            month, day, year = int(m_us.group(1)), int(m_us.group(2)), m_us.group(3)
            if year is None:
                year_int = default_year
                assumptions.append(f"Assumed year {default_year} for date {month}/{day}.")
            else:
                year_int = int(year) + 2000 if len(year) == 2 else int(year)
            try:
                date_str = datetime(year_int, month, day).strftime("%Y-%m-%d")
            except ValueError:
                pass

    # Format C: Month name + day (e.g., "Dec 7", "December 7, 2026")
    if not date_str:
        m_month = re.search(
            r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b",
            lower_text,
        )
        if m_month:
            mon_abbr = m_month.group(1)[:3].title()
            day = int(m_month.group(2))
            year_int = int(m_month.group(3)) if m_month.group(3) else default_year
            if not m_month.group(3):
                assumptions.append(f"Assumed year {default_year} for {mon_abbr} {day}.")
            try:
                date_str = datetime.strptime(f"{mon_abbr} {day} {year_int}", "%b %d %Y").strftime("%Y-%m-%d")
            except ValueError:
                pass

    # Format D: Day of week (e.g., "Monday", "Tue")
    if not date_str:
        for day_name, mapped_date in data_bank["day_to_date"].items():
            if re.search(rf"\b{day_name[:3]}(?:{day_name[3:]})?\b", lower_text):
                date_str = mapped_date
                assumptions.append(f"Mapped '{day_name.title()}' to schedule date {mapped_date}.")
                break

    # Assumption if no date was supplied
    if not date_str:
        date_str = data_bank["default_date"]
        assumptions.append(f"No date provided; assumed schedule start date {date_str}.")

    # --- 2. Parse Time (multiple formats) ---
    time_str = None

    # Format A: 12-hour with am/pm (e.g., "8am", "8:30 AM", "2:15pm")
    m_12h = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lower_text)
    if m_12h:
        hour = int(m_12h.group(1))
        minute = int(m_12h.group(2) or 0)
        meridiem = m_12h.group(3)
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            if meridiem == "pm" and hour != 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
            time_str = f"{hour:02d}:{minute:02d}"

    # Format B: 24-hour HH:MM (e.g., "08:00", "14:30")
    if not time_str:
        m_24h = re.search(r"\b(\d{1,2}):(\d{2})\b", lower_text)
        if m_24h:
            hour, minute = int(m_24h.group(1)), int(m_24h.group(2))
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                time_str = f"{hour:02d}:{minute:02d}"

    # Assumption if no time was supplied
    if not time_str:
        time_str = "07:00"
        assumptions.append("No start time provided; assumed shift start 07:00.")

    return date_str, time_str, assumptions


def parse_duration_minutes(text: str) -> int | None:
    """Extract duration in minutes from minutes or hours."""
    lower_text = text.lower()
    min_match = re.search(r"(\d+)\s*(?:minutes|minute|mins|min)\b", lower_text)
    hr_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours|hour|hrs|hr)\b", lower_text)

    if min_match:
        val = int(min_match.group(1))
        return val if val > 0 else None
    if hr_match:
        val = int(round(float(hr_match.group(1)) * 60))
        return val if val > 0 else None
    return None


def make_independent_output_path(prefix: str, request_id: str) -> str:
    """Create a unique CSV path inside outputs/ independent of data/ sources."""
    ensure_output_dir()
    return os.path.join(OUTPUT_DIR, f"{prefix}_{request_id}.csv")


# ==============================================================================
# APPROVAL LIFECYCLE LOGGING (Draft -> Waiting for Approval / Approved / Rejected)
# ==============================================================================
VALID_STATUSES = {"Draft", "Waiting for Approval", "Approved", "Rejected"}


def log_schedule_status(
    request_id: str,
    tool_used: str,
    machine_id: str,
    downtime_start: str,
    downtime_duration_min: int,
    output_file: str,
    status: str,
    notes: str = "",
) -> None:
    """Append or update an entry in outputs/approval_log.csv."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid approval status: {status}")

    ensure_output_dir()
    columns = [
        "request_id",
        "timestamp",
        "tool_used",
        "machine_id",
        "downtime_start",
        "downtime_duration_min",
        "output_file",
        "status",
        "notes",
    ]

    if os.path.exists(APPROVAL_LOG_CSV):
        log_df = pd.read_csv(APPROVAL_LOG_CSV)
    else:
        log_df = pd.DataFrame(columns=columns)

    new_row = {
        "request_id": request_id,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "tool_used": tool_used,
        "machine_id": machine_id,
        "downtime_start": downtime_start,
        "downtime_duration_min": downtime_duration_min,
        "output_file": output_file,
        "status": status,
        "notes": notes,
    }

    log_df = pd.concat([log_df, pd.DataFrame([new_row])], ignore_index=True)
    safe_write_csv(log_df, APPROVAL_LOG_CSV)

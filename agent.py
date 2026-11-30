import re
from tools import reschedule

# Maps common station names/keywords to official machine IDs
MACHINE_ALIASES = {
    "MCH-01": ["mch-01", "5-axis cnc mill", "cnc mill", "cnc"],
    "MCH-02": ["mch-02", "automated deburring cell", "deburring", "debur"],
    "MCH-03": ["mch-03", "cnc turning lathe", "turning lathe", "lathe"],
    "MCH-04": ["mch-04", "sub-assembly bench a", "sub-assembly", "assembly 1"],
    "MCH-05": ["mch-05", "torque & seal station", "torque", "seal", "assembly 2"],
    "MCH-06": ["mch-06", "final inspection & pack", "final inspection", "pack", "assembly 3"],
    "MCH-07": ["mch-07", "precision fit & press cell", "precision fit", "press", "assembly 4"],
    "MCH-08": ["mch-08", "dynamic balance & test rig", "balance", "test rig", "assembly 5"],
}


def parse_request(text: str):
    """Extract (machine_id, downtime_start, downtime_duration_min) from user text."""
    lower_text = text.lower()

    # 1. Extract machine_id (checks exact MCH-XX first, then station aliases)
    machine_id = None
    id_match = re.search(r"\bmch-0[1-8]\b", lower_text)
    if id_match:
        machine_id = id_match.group(0).upper()
    else:
        for mid, aliases in MACHINE_ALIASES.items():
            if any(alias in lower_text for alias in aliases):
                machine_id = mid
                break

    # 2. Extract start date and time (e.g., "2026-12-07 08:00" or "2026-12-07 at 08:00")
    dt_match = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:at\s*)?(\d{1,2}:\d{2})", lower_text)
    downtime_start = None
    if dt_match:
        date_part = dt_match.group(1)
        hour_str, min_str = dt_match.group(2).split(":")
        downtime_start = f"{date_part} {int(hour_str):02d}:{min_str}"

    # 3. Extract duration in minutes or hours (e.g., "180 minutes", "3 hours", "1.5 hrs")
    downtime_duration_min = None
    min_match = re.search(r"(\d+)\s*(?:minutes|minute|mins|min)\b", lower_text)
    hr_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours|hour|hrs|hr)\b", lower_text)
    if min_match:
        downtime_duration_min = int(min_match.group(1))
    elif hr_match:
        downtime_duration_min = int(round(float(hr_match.group(1)) * 60))

    return machine_id, downtime_start, downtime_duration_min


def format_response(result) -> str:
    """Turn the tool's output into a readable report for the scheduler."""
    if result == "INVALID REQUEST":
        return "INVALID REQUEST"

    if result.get("status") == "no_changes_needed":
        return result["message"]

    lines = [
        f"Schedule updated for {result['machine_id']} downtime ({result['downtime_window']}).",
        f"Saved revised lineup to: {result['output_file']}",
        f"Impacted work orders: {result['impacted_work_orders_count']}\n",
    ]

    for c in result["changes"]:
        risk_flag = " [MISSES DUE DATE]" if c["misses_due_date"] else " [On Time]"
        lines.append(
            f"- {c['work_order_id']} ({c['customer_name']} | Priority: {c['priority']}): "
            f"{c['old_completion']} -> {c['new_completion']} "
            f"(+{c['delay_min']} min, Due: {c['due_date']}){risk_flag}"
        )

    return "\n".join(lines)


def run_agent(user_message: str) -> str:
    machine_id, downtime_start, downtime_duration_min = parse_request(user_message)

    if not all([machine_id, downtime_start, downtime_duration_min]):
        return (
            "INVALID REQUEST\n"
            "Please include a machine (e.g., MCH-01 or CNC), a start time "
            "(YYYY-MM-DD HH:MM), and a duration (e.g., 180 minutes or 3 hours)."
        )

    result = reschedule(machine_id, downtime_start, downtime_duration_min)
    return format_response(result)


if __name__ == "__main__":
    print("Production Scheduler Agent (Local Mode - No API Key) ready. Type 'exit' to quit.\n")
    while True:
        user_input = input("Scheduler: ")
        if user_input.strip().lower() in {"exit", "quit"}:
            break
        print(f"\nAgent:\n{run_agent(user_input)}\n")

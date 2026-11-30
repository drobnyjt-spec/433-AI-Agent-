import os
from datetime import datetime, timedelta
import pandas as pd
from guardrails import (
    MASTER_CSV,
    SCHEDULE_CSV,
    safe_write_csv,
    make_independent_output_path,
)

SHIFT_START_HOUR = 7
SHIFT_END_HOUR = 17
PRIORITY_RANK = {"High": 1, "Medium": 2, "Low": 3}


def _next_valid_slot(earliest_dt: datetime, duration_min: int) -> datetime:
    """Return earliest start >= earliest_dt that fits inside a 07:00-17:00 weekday shift."""
    dt = earliest_dt
    while True:
        while dt.weekday() >= 5:  # Skip Saturday/Sunday
            dt = (dt + timedelta(days=1)).replace(hour=SHIFT_START_HOUR, minute=0, second=0)
        shift_start = dt.replace(hour=SHIFT_START_HOUR, minute=0, second=0)
        shift_end = dt.replace(hour=SHIFT_END_HOUR, minute=0, second=0)
        if dt < shift_start:
            dt = shift_start
        if dt + timedelta(minutes=duration_min) <= shift_end:
            return dt
        dt = (dt + timedelta(days=1)).replace(hour=SHIFT_START_HOUR, minute=0, second=0)


def _book_machine(bookings: dict, machine_id: str, earliest_dt: datetime, duration_min: int):
    """Find and reserve the earliest non-overlapping slot on a machine."""
    candidate = _next_valid_slot(earliest_dt, duration_min)
    while True:
        cand_end = candidate + timedelta(minutes=duration_min)
        conflict_end = None
        for b_start, b_end in sorted(bookings[machine_id]):
            if candidate < b_end and cand_end > b_start:
                conflict_end = b_end
                break
        if conflict_end is None:
            bookings[machine_id].append((candidate, cand_end))
            return candidate, cand_end
        candidate = _next_valid_slot(conflict_end, duration_min)


# ==============================================================================
# TOOL 1: RESCHEDULE
# ==============================================================================
def reschedule(
    machine_id: str,
    downtime_start: str,
    downtime_duration_min: int,
    output_path: str | None = None,
) -> dict | str:
    """
    Tool 1: Reschedule
    Removes unfinished operations for work orders impacted by a machine outage,
    re-orders them by priority (High -> Medium -> Low) and due date, recalculates
    process times from master data, backlogs them after the shutdown, and writes
    an independent CSV schedule inside outputs/.
    """
    # 1. Validate files and inputs against data bank
    if not (os.path.exists(MASTER_CSV) and os.path.exists(SCHEDULE_CSV)):
        return "INVALID REQUEST"

    if not isinstance(downtime_duration_min, int) or downtime_duration_min <= 0:
        return "INVALID REQUEST"

    try:
        dt_start = datetime.strptime(downtime_start, "%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return "INVALID REQUEST"

    master_df = pd.read_csv(MASTER_CSV)
    sched_df = pd.read_csv(SCHEDULE_CSV)

    if machine_id not in set(master_df["machine_id"].unique()):
        return "INVALID REQUEST"

    dt_end = dt_start + timedelta(minutes=downtime_duration_min)
    sched_df["start_dt"] = pd.to_datetime(sched_df["scheduled_start"])
    sched_df["end_dt"] = pd.to_datetime(sched_df["scheduled_end"])

    # 2. Identify work orders that use the down machine at or after downtime_start
    impacted_wo_ids = set(
        sched_df[
            (sched_df["machine_id"] == machine_id) & (sched_df["end_dt"] > dt_start)
        ]["work_order_id"].unique()
    )

    if not impacted_wo_ids:
        return {
            "status": "no_changes_needed",
            "message": f"No scheduled operations on {machine_id} are affected after {downtime_start}.",
            "output_file": "None (no changes needed)",
        }

    # 3. Separate locked rows (unaffected WOs + already completed steps) vs. rows to reschedule
    is_to_reschedule = (
        sched_df["work_order_id"].isin(impacted_wo_ids) & (sched_df["end_dt"] > dt_start)
    )
    locked_df = sched_df[~is_to_reschedule].copy()
    requeue_df = sched_df[is_to_reschedule].copy()

    # Record original completion times for before/after comparison
    old_completions = sched_df.groupby("work_order_id")["end_dt"].max().to_dict()

    # 4. Initialize machine bookings with locked operations + the downtime block
    all_machines = set(master_df["machine_id"].unique())
    bookings = {mid: [] for mid in all_machines}
    for _, row in locked_df.iterrows():
        bookings[row["machine_id"]].append(
            (row["start_dt"].to_pydatetime(), row["end_dt"].to_pydatetime())
        )
    bookings[machine_id].append((dt_start, dt_end))  # Backlog window

    # 5. Rank impacted work orders by Priority -> Due Date -> Work Order ID
    wo_meta = (
        requeue_df.groupby("work_order_id")
        .agg(
            customer_id=("customer_id", "first"),
            customer_name=("customer_name", "first"),
            priority=("priority", "first"),
            due_date=("due_

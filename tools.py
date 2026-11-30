import os
from datetime import datetime, timedelta
import pandas as pd

MASTER_CSV = "data/production_master_data.csv"
SCHEDULE_CSV = "data/weekly_production_schedule.csv"
OUTPUT_CSV = "data/revised_weekly_schedule.csv"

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


def reschedule(machine_id: str, downtime_start: str, downtime_duration_min: int) -> dict | str:
    """
    Tool 1: Reschedule
    Removes unfinished operations for work orders impacted by a machine outage,
    re-orders them by priority (High -> Medium -> Low) and due date, recalculates
    process times from master data, backlogs them after the shutdown, and writes
    a revised CSV schedule.
    """
    # 1. Validate files and inputs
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
            "output_file": SCHEDULE_CSV,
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
        bookings[row["machine_id"]].append((row["start_dt"].to_pydatetime(), row["end_dt"].to_pydatetime()))
    bookings[machine_id].append((dt_start, dt_end))  # Backlog window

    # 5. Rank impacted work orders by Priority -> Due Date -> Work Order ID
    wo_meta = (
        requeue_df.groupby("work_order_id")
        .agg(
            customer_id=("customer_id", "first"),
            customer_name=("customer_name", "first"),
            priority=("priority", "first"),
            due_date=("due_date", "first"),
            product_id=("product_id", "first"),
            product_name=("product_name", "first"),
            order_quantity=("order_quantity", "first"),
            earliest_orig_start=("start_dt", "min"),
        )
        .reset_index()
    )
    wo_meta["priority_rank"] = wo_meta["priority"].map(PRIORITY_RANK).fillna(99)
    wo_meta = wo_meta.sort_values(by=["priority_rank", "due_date", "work_order_id"])

    # Build lookup for master process times: (product_id, step_sequence) -> row
    master_lookup = master_df.set_index(["product_id", "step_sequence"]).to_dict("index")

    # 6. Recalculate process times and schedule backlogged steps
    new_rows = []
    for _, wo in wo_meta.iterrows():
        wo_id = wo["work_order_id"]
        pid = wo["product_id"]
        qty = int(wo["order_quantity"])

        # Start no earlier than downtime_start or the end of any already-completed step
        completed_steps = locked_df[locked_df["work_order_id"] == wo_id]
        if not completed_steps.empty:
            prev_end = max(completed_steps["end_dt"].max().to_pydatetime(), dt_start)
        else:
            prev_end = max(wo["earliest_orig_start"].to_pydatetime(), dt_start)

        wo_steps = requeue_df[requeue_df["work_order_id"] == wo_id].sort_values("step_sequence")
        for _, step in wo_steps.iterrows():
            seq = int(step["step_sequence"])
            m_info = master_lookup[(pid, seq)]
            mid = m_info["machine_id"]
            setup_min = int(m_info["setup_time_min"])
            run_min = int(m_info["cycle_time_per_unit_min"]) * qty
            total_min = setup_min + run_min

            start_dt, end_dt = _book_machine(bookings, mid, prev_end, total_min)
            prev_end = end_dt

            new_rows.append({
                "work_order_id": wo_id,
                "customer_id": wo["customer_id"],
                "customer_name": wo["customer_name"],
                "priority": wo["priority"],
                "due_date": wo["due_date"],
                "product_id": pid,
                "product_name": wo["product_name"],
                "order_quantity": qty,
                "step_sequence": seq,
                "machine_id": mid,
                "station_name": m_info["station_name"],
                "scheduled_date": start_dt.strftime("%Y-%m-%d"),
                "day_of_week": start_dt.strftime("%A"),
                "scheduled_start": start_dt.strftime("%Y-%m-%d %H:%M"),
                "scheduled_end": end_dt.strftime("%Y-%m-%d %H:%M"),
                "setup_time_min": setup_min,
                "run_time_min": run_min,
                "total_duration_min": total_min,
                "status": "Rescheduled",
            })

    # 7. Combine locked + rescheduled rows and save to a new CSV
    locked_clean = locked_df.drop(columns=["start_dt", "end_dt"])
    revised_df = pd.concat([locked_clean, pd.DataFrame(new_rows)], ignore_index=True)
    revised_df = revised_df.sort_values(
        by=["scheduled_start", "machine_id", "work_order_id"]
    ).reset_index(drop=True)
    revised_df.to_csv(OUTPUT_CSV, index=False)

    # 8. Build concise impact summary for the AI agent
    revised_df["end_dt"] = pd.to_datetime(revised_df["scheduled_end"])
    new_completions = revised_df.groupby("work_order_id")["end_dt"].max().to_dict()

    changes = []
    for _, wo in wo_meta.iterrows():
        wo_id = wo["work_order_id"]
        old_end = old_completions[wo_id]
        new_end = new_completions[wo_id]
        delay_min = int((new_end - old_end).total_seconds() // 60)
        due_dt = datetime.strptime(wo["due_date"], "%Y-%m-%d").replace(hour=SHIFT_END_HOUR, minute=0)
        changes.append({
            "work_order_id": wo_id,
            "customer_name": wo["customer_name"],
            "priority": wo["priority"],
            "due_date": wo["due_date"],
            "old_completion": old_end.strftime("%Y-%m-%d %H:%M"),
            "new_completion": new_end.strftime("%Y-%m-%d %H:%M"),
            "delay_min": delay_min,
            "misses_due_date": new_end > due_dt,
        })

    return {
        "status": "success",
        "machine_id": machine_id,
        "downtime_window": f"{downtime_start} to {dt_end.strftime('%Y-%m-%d %H:%M')}",
        "output_file": OUTPUT_CSV,
        "impacted_work_orders_count": len(changes),
        "changes": changes,
    }

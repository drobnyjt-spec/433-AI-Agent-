from datetime import datetime
from tools import reschedule, ripple
from guardrails import (
    MAX_RETRIES,
    APPROVAL_LOG_CSV,
    load_data_bank,
    validate_machine_against_databank,
    parse_flexible_datetime,
    parse_duration_minutes,
    make_independent_output_path,
    log_schedule_status,
)

RIPPLE_KEYWORDS = ["ripple", "impact", "impacted", "affected", "missed", "check", "which orders"]


def format_reschedule(result: dict, assumptions: list[str]) -> str:
    if result.get("status") == "no_changes_needed":
        return result["message"]

    moved = [c for c in result["changes"] if c["delay_min"] != 0]
    lines = [
        f"[Tool: Reschedule] Proposed schedule for {result['machine_id']} ({result['downtime_window']})",
        f"Independent Draft CSV: {result['output_file']}",
        f"Work orders shifted: {len(moved)} of {result['impacted_work_orders_count']}",
    ]
    if assumptions:
        lines.append("Assumptions applied:")
        for a in assumptions:
            lines.append(f"  * {a}")
    lines.append("")
    for c in moved:
        risk_flag = " [MISSES DUE DATE]" if c["misses_due_date"] else " [On Time]"
        lines.append(
            f"- {c['work_order_id']} ({c['customer_name']} | Priority: {c['priority']}): "
            f"{c['old_completion']} -> {c['new_completion']} "
            f"({c['delay_min']:+d} min, Due: {c['due_date']}){risk_flag}"
        )
    return "\n".join(lines)


def format_ripple(result: dict, assumptions: list[str]) -> str:
    if result.get("status") == "no_impact":
        return (
            f"[Tool: Ripple] No orders scheduled on {result['machine_id']} "
            f"({result['station_name']}) during {result['downtime_window']}.\n"
            f"Independent Report CSV: {result['output_file']}"
        )

    lines = [
        f"[Tool: Ripple] Impact report for {result['machine_id']} ({result['station_name']}) "
        f"| Bottleneck: {result['is_shared_bottleneck']}",
        f"Downtime window: {result['downtime_window']}",
        f"Independent Report CSV: {result['output_file']}",
        f"Orders impacted: {result['impacted_count']}",
    ]
    if assumptions:
        lines.append("Assumptions applied:")
        for a in assumptions:
            lines.append(f"  * {a}")
    lines.append("")
    for o in result["impacted_orders"]:
        risk_flag = " [DUE DATE AT RISK]" if o["due_date_at_risk"] else " [Buffer Available]"
        lines.append(
            f"- {o['work_order_id']} | Priority: {o['priority']} | {o['customer_name']} ({o['product_id']})\n"
            f"  Missed slot: Step {o['impacted_step']} ({o['scheduled_start']} to {o['scheduled_end']}) | "
            f"Downstream steps affected: {o['downstream_steps_affected']} | Due: {o['due_date']}{risk_flag}"
        )
    return "\n".join(lines)


def collect_valid_request(initial_input: str, data_bank: dict):
    """
    Guardrail: Retries up to MAX_RETRIES (5) times if machine or duration does not
    directly match the data bank. Returns None if all 5 attempts fail.
    """
    current_input = initial_input

    for attempt in range(1, MAX_RETRIES + 1):
        use_ripple = any(word in current_input.lower() for word in RIPPLE_KEYWORDS)
        machine_id = validate_machine_against_databank(current_input, data_bank)
        date_part, time_part, assumptions = parse_flexible_datetime(current_input, data_bank)
        duration_min = parse_duration_minutes(current_input)

        if machine_id and duration_min:
            return {
                "use_ripple": use_ripple,
                "machine_id": machine_id,
                "date_part": date_part,
                "time_part": time_part,
                "duration_min": duration_min,
                "assumptions": assumptions,
            }

        if attempt < MAX_RETRIES:
            missing = []
            if not machine_id:
                missing.append("a valid machine ID (MCH-01 to MCH-08) or exact station name from master data")
            if not duration_min:
                missing.append("a positive downtime duration (e.g., 180 minutes or 3 hours)")

            print(
                f"\nAgent (Attempt {attempt}/{MAX_RETRIES}): Could not match request to data bank. "
                f"Please provide {' and '.join(missing)}."
            )
            current_input = input("Scheduler (retry): ")
            if current_input.strip().lower() in {"exit", "quit"}:
                return None

    return None


def handle_approval_workflow(req: dict, data_bank: dict):
    """
    Shows the proposed schedule to the scheduler, logs it as 'Draft', and manages
    status transitions: Draft -> Approved | Waiting for Approval (on change) | Rejected.
    """
    request_id = f"REQ-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    current_status = "Draft"

    while True:
        downtime_start = f"{req['date_part']} {req['time_part']}"
        out_path = make_independent_output_path(
            f"reschedule_{current_status.lower().replace(' ', '_')}", request_id
        )
        result = reschedule(req["machine_id"], downtime_start, req["duration_min"], output_path=out_path)

        if isinstance(result, str):
            print(f"\nAgent:\nINVALID REQUEST\n")
            return

        # Log the generated proposal (Draft on first run, Waiting for Approval after a change)
        log_schedule_status(
            request_id=request_id,
            tool_used="reschedule",
            machine_id=req["machine_id"],
            downtime_start=downtime_start,
            downtime_duration_min=req["duration_min"],
            output_file=result["output_file"],
            status=current_status,
            notes="; ".join(req["assumptions"]) if req["assumptions"] else "Initial proposal",
        )

        print(f"\nAgent:\n{format_reschedule(result, req['assumptions'])}")
        print(f"\n[Status: {current_status} | Logged in {APPROVAL_LOG_CSV}]")
        decision = input("Scheduler Approval — type 'approve', 'change', or 'reject': ").strip().lower()

        if decision == "approve":
            log_schedule_status(
                request_id=request_id,
                tool_used="reschedule",
                machine_id=req["machine_id"],
                downtime_start=downtime_start,
                downtime_duration_min=req["duration_min"],
                output_file=result["output_file"],
                status="Approved",
                notes="Approved by scheduler",
            )
            print(f"\nAgent: Request {request_id} marked as APPROVED. (Source CSVs remain read-only.)\n")
            return

        elif decision == "reject":
            log_schedule_status(
                request_id=request_id,
                tool_used="reschedule",
                machine_id=req["machine_id"],
                downtime_start=downtime_start,
                downtime_duration_min=req["duration_min"],
                output_file=result["output_file"],
                status="Rejected",
                notes="Rejected by scheduler",
            )
            print(f"\nAgent: Request {request_id} moved to REJECTED.\n")
            return

        elif decision == "change":
            new_input = input("Enter revised downtime request: ")
            updated_req = collect_valid_request(new_input, data_bank)
            if not updated_req:
                print("\nAgent:\nINVALID REQUEST\n")
                return
            req = updated_req
            current_status = "Waiting for Approval"
            print(f"\nAgent: Request updated. Status changed to WAITING FOR APPROVAL...")

        else:
            print("Please type 'approve', 'change', or 'reject'.")


if __name__ == "__main__":
    data_bank = load_data_bank()
    print("Production Scheduler Agent (Guardrails Active | Read-Only Sources) ready. Type 'exit' to quit.\n")

    while True:
        user_input = input("Scheduler: ")
        if user_input.strip().lower() in {"exit", "quit"}:
            break

        parsed = collect_valid_request(user_input, data_bank)
        if not parsed:
            print("\nAgent:\nINVALID REQUEST\n")
            continue

        if parsed["use_ripple"]:
            req_id = f"RIP-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            out_path = make_independent_output_path("ripple_report", req_id)
            result = ripple(
                parsed["machine_id"],
                parsed["date_part"],
                parsed["time_part"],
                parsed["duration_min"],
                output_path=out_path,
            )
            if isinstance(result, str):
                print("\nAgent:\nINVALID REQUEST\n")
            else:
                print(f"\nAgent:\n{format_ripple(result, parsed['assumptions'])}\n")
        else:
            handle_approval_workflow(parsed, data_bank)

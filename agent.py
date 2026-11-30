
import json
import os
from openai import OpenAI
from tools import reschedule

# Uses GitHub Models by default (set GITHUB_TOKEN in your environment)
client = OpenAI(
    base_url="https://models.inference.ai.azure.com",
    api_key=os.environ["GITHUB_TOKEN"],
)

MODEL_NAME = "gpt-4o-mini"

SYSTEM_PROMPT = """
You are a Production Scheduling Assistant.
When a scheduler reports a machine breakdown or downtime, call the `reschedule` tool
using the exact machine_id (MCH-01 to MCH-08), downtime_start (YYYY-MM-DD HH:MM),
and downtime_duration_min (integer minutes).

Machine reference:
- MCH-01: 5-Axis CNC Mill
- MCH-02: Automated Deburring Cell
- MCH-03: CNC Turning Lathe
- MCH-04: Sub-Assembly Bench A
- MCH-05: Torque & Seal Station
- MCH-06: Final Inspection & Pack
- MCH-07: Precision Fit & Press Cell
- MCH-08: Dynamic Balance & Test Rig

If the tool returns "INVALID REQUEST", tell the user the request was invalid and ask
for the missing or corrected machine ID, start time, or duration.
Otherwise, summarize which work orders moved, their new completion times, and flag any
missed customer due dates.
"""

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "reschedule",
            "description": "Alters the weekly production schedule around a machine downtime window using priority ranking and saves a revised CSV.",
            "parameters": {
                "type": "object",
                "properties": {
                    "machine_id": {
                        "type": "string",
                        "description": "Machine ID from MCH-01 to MCH-08 (e.g., 'MCH-01').",
                    },
                    "downtime_start": {
                        "type": "string",
                        "description": "Outage start time in 'YYYY-MM-DD HH:MM' format.",
                    },
                    "downtime_duration_min": {
                        "type": "integer",
                        "description": "Length of the machine outage in minutes (must be > 0).",
                    },
                },
                "required": ["machine_id", "downtime_start", "downtime_duration_min"],
            },
        },
    }
]


def run_agent(user_message: str):
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]

    response = client.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        tools=TOOL_DEFINITIONS,
        tool_choice="auto",
    )

    assistant_msg = response.choices[0].message
    messages.append(assistant_msg)

    # Execute tool if the model requested it
    if assistant_msg.tool_calls:
        for tool_call in assistant_msg.tool_calls:
            if tool_call.function.name == "reschedule":
                args = json.loads(tool_call.function.arguments)
                result = reschedule(**args)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": json.dumps(result) if isinstance(result, dict) else str(result),
                })

        # Get final natural-language summary from the agent
        final_response = client.chat.completions.create(
            model=MODEL_NAME,
            messages=messages,
        )
        return final_response.choices[0].message.content

    return assistant_msg.content


if __name__ == "__main__":
    print("Production Scheduler Agent ready. Type 'exit' to quit.\n")
    while True:
        user_input = input("Scheduler: ")
        if user_input.strip().lower() in {"exit", "quit"}:
            break
        reply = run_agent(user_input)
        print(f"\nAgent:\n{reply}\n")

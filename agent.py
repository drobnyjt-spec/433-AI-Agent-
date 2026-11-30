from google import genai
from google.genai import types
from tools import reschedule

# Automatically reads the GEMINI_API_KEY environment variable
client = genai.Client()

MODEL_NAME = "gemini-3.8-flash"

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


def run_agent(user_message: str) -> str:
    # Passing `reschedule` directly enables automatic function calling:
    # Gemini extracts the arguments, runs tools.reschedule(), and summarizes the result.
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=user_message,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            tools=[reschedule],
        ),
    )
    return response.text


if __name__ == "__main__":
    print("Production Scheduler Agent ready. Type 'exit' to quit.\n")
    while True:
        user_input = input("Scheduler: ")
        if user_input.strip().lower() in {"exit", "quit"}:
            break
        reply = run_agent(user_input)
        print(f"\nAgent:\n{reply}\n")

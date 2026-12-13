from dotenv import load_dotenv
from agents.planner_agent import run_planner
from agents.developer_agent import run_developer

load_dotenv()

def run_pipeline(goal: str):
    print(f"\n Goal received: {goal}")
    print("=" * 50)

    # Step 1: Plan
    plan = run_planner(goal)
    print("\n--- PLAN ---")
    print(plan)

    # Step 2: Code
    files = run_developer(goal, plan)

    return plan, files
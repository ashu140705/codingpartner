import os
from dotenv import load_dotenv
from orchestrator import run_pipeline
from agents.nl_modifier_agent import run_nl_modifier
from utils import save_files

load_dotenv()

def phase1_generate():
    print("\n--- PHASE 1: Generate New Project ---")
    goal = input("\nDescribe your project goal:\n> ")

    if not goal.strip():
        print("Please enter a valid goal.")
        return

    plan, files = run_pipeline(goal)

    print("\n--- SAVING FILES ---")
    save_files(files, output_dir="output")

    print("\nDone! Check the output/ folder for your generated code.")
    print(f"Total files created: {len(files)}")
    print("\nTo run your generated project:")
    print("  cd output && python app.py")


def phase2_modify():
    print("\n--- PHASE 2: Modify Existing Project ---")

    # Check if output folder has files
    if not os.path.exists("output") or not os.listdir("output"):
        print("\nNo generated code found!")
        print("Please run Phase 1 first to generate a project.")
        return

    # Show existing files
    print("\nExisting files in output/:")
    for root, dirs, files in os.walk("output"):
        for file in files:
            filepath = os.path.join(root, file)
            print(f"  - {filepath}")

    # Get instruction
    print("\nWhat would you like to change or add?")
    print("Examples:")
    print("  - add a 5-day weather forecast")
    print("  - add a search history feature")
    print("  - add error handling for invalid cities")
    print("  - make the UI look better with Bootstrap")

    instruction = input("\nYour instruction:\n> ")

    if not instruction.strip():
        print("Please enter a valid instruction.")
        return

    modified_files = run_nl_modifier(instruction)

    if not modified_files:
        print("No files were modified.")
        return

    print("\n--- SAVING MODIFIED FILES ---")
    save_files(modified_files, output_dir="output")

    print("\nDone! Your code has been updated.")
    print(f"Files modified: {list(modified_files.keys())}")
    print("\nRestart your Flask app to see the changes:")
    print("  cd output && python app.py")


def main():
    print("=" * 50)
    print("   Autonomous Coding Partner")
    print("=" * 50)

    while True:
        print("\nWhat would you like to do?")
        print("  1. Generate a new project (Phase 1)")
        print("  2. Modify existing project (Phase 2)")
        print("  3. Exit")

        choice = input("\nEnter your choice (1/2/3):\n> ").strip()

        if choice == "1":
            phase1_generate()

        elif choice == "2":
            phase2_modify()

        elif choice == "3":
            print("\nGoodbye!")
            break

        else:
            print("Invalid choice. Please enter 1, 2, or 3.")

        # After each action, ask if they want to continue
        again = input("\nWould you like to do something else? (yes/no):\n> ").strip().lower()
        if again not in ["yes", "y"]:
            print("\nGoodbye!")
            break


if __name__ == "__main__":
    main()
import os

def save_files(files: dict, output_dir: str = "output"):
    """Saves all generated files to the output/ folder."""
    os.makedirs(output_dir, exist_ok=True)

    for filename, content in files.items():
        filepath = os.path.join(output_dir, filename)
        # Create subdirectories if filename has folders in it
        os.makedirs(os.path.dirname(filepath), exist_ok=True) if os.path.dirname(filepath) else None
        with open(filepath, "w") as f:
            f.write(content)
        print(f"  Saved: {filepath}")
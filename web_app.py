from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, join_room, leave_room, emit
import os
import json
import threading
import random
import string
import subprocess
import sys
import socket as socket_lib
import shutil
import datetime
import re
from dotenv import load_dotenv
from orchestrator import run_pipeline
from agents.nl_modifier_agent import run_nl_modifier
from utils import save_files
from groq import Groq

load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = 'codingpartner_secret_2024'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='eventlet')

rooms = {}
progress_lock = threading.Lock()
runners = {}

PROJECTS_DIR = "saved_projects"
os.makedirs(PROJECTS_DIR, exist_ok=True)


def generate_room_code():
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))


def get_room(code):
    if code not in rooms:
        rooms[code] = {'users': {}, 'files': [], 'progress': [], 'goal': ''}
    return rooms[code]


def log_to_room(room_code, msg):
    room = get_room(room_code)
    with progress_lock:
        room['progress'].append(msg)
    socketio.emit('progress_update', {'logs': room['progress']}, room=room_code)


def find_free_port():
    with socket_lib.socket(socket_lib.AF_INET, socket_lib.SOCK_STREAM) as s:
        s.bind(('', 0))
        s.setsockopt(socket_lib.SOL_SOCKET, socket_lib.SO_REUSEADDR, 1)
        return s.getsockname()[1]


def load_room_files(room_code):
    files = []
    output_dir = os.path.join("rooms", room_code)
    if os.path.exists(output_dir):
        for root, dirs, filenames in os.walk(output_dir):
            # Skip internal files
            filenames = [f for f in filenames if not f.startswith('_')]
            dirs[:] = [d for d in dirs if not d.startswith('_')]
            for f in filenames:
                filepath = os.path.join(root, f)
                rel = os.path.relpath(filepath, output_dir)
                # Always use forward slashes for consistency
                rel = rel.replace('\\', '/')
                try:
                    with open(filepath, "r", encoding="utf-8", errors="ignore") as fh:
                        content = fh.read()
                    files.append({"name": rel, "content": content})
                except Exception:
                    pass
    return files


# ─── Pages ────────────────────────────────────────
@app.route("/")
def index():
    return render_template("dashboard.html")


# ─── Room API ─────────────────────────────────────
@app.route("/api/create-room", methods=["POST"])
def create_room():
    data = request.json
    username = data.get("username", "User").strip()
    code = generate_room_code()
    rooms[code] = {'users': {}, 'files': [], 'progress': [], 'goal': ''}
    return jsonify({"room_code": code})


@app.route("/api/check-room", methods=["POST"])
def check_room():
    data = request.json
    code = data.get("room_code", "").strip().upper()
    if code in rooms:
        return jsonify({"exists": True})
    return jsonify({"exists": False})


# ─── SocketIO ─────────────────────────────────────
@socketio.on('join_room')
def on_join(data):
    room_code = data.get('room_code', '').upper()
    username = data.get('username', 'User')
    room = get_room(room_code)
    join_room(room_code)
    room['users'][request.sid] = username
    emit('users_update', {'users': list(room['users'].values())}, room=room_code)
    emit('files_update', {'files': room['files'], 'modified': []}, room=room_code)
    emit('progress_update', {'logs': room['progress']}, room=room_code)
    emit('room_notification', {'msg': f"{username} joined the room"}, room=room_code)
    if room_code in runners:
        emit('runner_status', {
            'status': 'running',
            'port': runners[room_code]['port'],
            'url': f"http://127.0.0.1:{runners[room_code]['port']}"
        }, room=room_code)


@socketio.on('disconnect')
def on_disconnect():
    for room_code, room in rooms.items():
        if request.sid in room['users']:
            username = room['users'].pop(request.sid)
            emit('users_update', {'users': list(room['users'].values())}, room=room_code)
            emit('room_notification', {'msg': f"{username} left the room"}, room=room_code)
            break


# ─── Generate ─────────────────────────────────────
@app.route("/api/generate", methods=["POST"])
def generate():
    data = request.json
    goal = data.get("goal", "").strip()
    room_code = data.get("room_code", "").upper()
    if not goal:
        return jsonify({"error": "Please enter a project goal."}), 400
    room = get_room(room_code)
    with progress_lock:
        room['progress'] = []
    output_dir = os.path.join("rooms", room_code)

    def run():
        try:
            if os.path.exists(output_dir):
                shutil.rmtree(output_dir)
            os.makedirs(output_dir)
            log_to_room(room_code, "Cleared previous project files...")
            log_to_room(room_code, "Planner Agent is thinking...")
            plan, files = run_pipeline(goal)
            log_to_room(room_code, "Plan created successfully!")
            log_to_room(room_code, "Developer Agent writing code...")
            save_files(files, output_dir=output_dir)
            log_to_room(room_code, f"DONE: {len(files)} files generated!")
            log_to_room(room_code, "FILES:" + json.dumps(list(files.keys())))
            room['files'] = load_room_files(room_code)
            room['goal'] = goal
            # No modified files on fresh generation
            socketio.emit('files_update', {'files': room['files'], 'modified': []}, room=room_code)
        except Exception as e:
            log_to_room(room_code, f"ERROR: {str(e)}")

    threading.Thread(target=run).start()
    return jsonify({"status": "started"})


# ─── Modify ───────────────────────────────────────
@app.route("/api/modify", methods=["POST"])
def modify():
    data = request.json
    instruction = data.get("instruction", "").strip()
    room_code = data.get("room_code", "").upper()
    username = data.get("username", "Someone")
    if not instruction:
        return jsonify({"error": "Please enter an instruction."}), 400
    output_dir = os.path.join("rooms", room_code)
    if not os.path.exists(output_dir) or not os.listdir(output_dir):
        return jsonify({"error": "No project found. Generate one first!"}), 400
    delete_keywords = ["delete", "clear", "remove", "clean", "reset", "wipe", "start over", "start fresh"]
    if any(kw in instruction.lower() for kw in delete_keywords):
        return jsonify({"status": "delete"})
    room = get_room(room_code)
    with progress_lock:
        room['progress'] = []

    def run():
        try:
            log_to_room(room_code, f"{username} is modifying the project...")
            log_to_room(room_code, "Reading existing code files...")
            modified_files = run_nl_modifier(instruction, output_dir=output_dir)
            if not modified_files:
                log_to_room(room_code, "ERROR: No files were modified.")
                return

            # Collect modified names — always use forward slashes
            modified_names = []
            for filename in modified_files.keys():
                clean_name = filename.replace('\\', '/')
                modified_names.append(clean_name)
                log_to_room(room_code, f"UPDATED_FILE:{clean_name}")

            save_files(modified_files, output_dir=output_dir)
            log_to_room(room_code, f"DONE: {len(modified_files)} file(s) updated!")
            log_to_room(room_code, "FILES:" + json.dumps(modified_names))
            room['files'] = load_room_files(room_code)

            # Send modified names so frontend highlights them correctly
            socketio.emit('files_update', {
                'files': room['files'],
                'modified': modified_names
            }, room=room_code)

        except Exception as e:
            log_to_room(room_code, f"ERROR: {str(e)}")

    threading.Thread(target=run).start()
    return jsonify({"status": "started"})


# ─── Clear ────────────────────────────────────────
@app.route("/api/clear", methods=["POST"])
def clear_output():
    data = request.json or {}
    room_code = data.get("room_code", "").upper()
    output_dir = os.path.join("rooms", room_code)
    if os.path.exists(output_dir):
        shutil.rmtree(output_dir)
    os.makedirs(output_dir)
    room = get_room(room_code)
    room['files'] = []
    with progress_lock:
        room['progress'] = []
    socketio.emit('files_update', {'files': [], 'modified': []}, room=room_code)
    return jsonify({"status": "cleared"})


# ─── Files ────────────────────────────────────────
@app.route("/api/files", methods=["POST"])
def get_files():
    data = request.json or {}
    room_code = data.get("room_code", "").upper()
    return jsonify({"files": load_room_files(room_code)})


# ─── Code Explanation ─────────────────────────────
@app.route("/api/explain", methods=["POST"])
def explain_code():
    data = request.json
    filename = data.get("filename", "")
    content = data.get("content", "")
    all_files = data.get("all_files", [])
    room_code = data.get("room_code", "").upper()
    goal = rooms.get(room_code, {}).get('goal', '')
    client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    files_summary = "\n".join([f"- {f['name']}" for f in all_files])
    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        max_tokens=1500,
        messages=[
            {
                "role": "system",
                "content": """You are a helpful code explainer. Respond ONLY in this exact JSON format:
{
  "what_it_does": "2-3 sentences explaining what this file does",
  "key_parts": ["part 1", "part 2", "part 3"],
  "connects_to": ["file1.py - reason", "file2.html - reason"],
  "architecture": {
    "nodes": [{"id": "1", "label": "File Name", "type": "entry"}],
    "edges": [{"from": "1", "to": "2", "label": "renders"}]
  }
}
Node types: entry, template, static, config, database, agent"""
            },
            {
                "role": "user",
                "content": f"Project goal: {goal}\nAll files: {files_summary}\nFile: {filename}\nContent:\n{content[:2000]}\nExplain this file."
            }
        ]
    )
    raw = response.choices[0].message.content.strip()
    try:
        if "```json" in raw:
            raw = raw.split("```json")[1].split("```")[0].strip()
        elif "```" in raw:
            raw = raw.split("```")[1].split("```")[0].strip()
        result = json.loads(raw)
        return jsonify({"success": True, "data": result})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


# ─── Save Project ─────────────────────────────────
@app.route("/api/save-project", methods=["POST"])
def save_project():
    data = request.json
    room_code = data.get("room_code", "").upper()
    project_name = data.get("project_name", "").strip()
    if not project_name:
        return jsonify({"error": "Please enter a project name."}), 400
    output_dir = os.path.join("rooms", room_code)
    if not os.path.exists(output_dir) or not os.listdir(output_dir):
        return jsonify({"error": "No project files to save."}), 400
    safe_name = "".join(c for c in project_name if c.isalnum() or c in (' ', '-', '_')).strip()
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    project_id = f"{safe_name}_{timestamp}"
    project_dir = os.path.join(PROJECTS_DIR, project_id)
    shutil.copytree(output_dir, project_dir)
    meta = {
        "id": project_id,
        "name": project_name,
        "goal": rooms.get(room_code, {}).get('goal', ''),
        "created_at": datetime.datetime.now().strftime("%d %b %Y, %H:%M"),
        "files": [f for f in os.listdir(project_dir) if os.path.isfile(os.path.join(project_dir, f)) and not f.startswith('_')]
    }
    with open(os.path.join(project_dir, "_meta.json"), "w") as f:
        json.dump(meta, f)
    return jsonify({"success": True, "project_id": project_id, "message": f'Project "{project_name}" saved!'})


@app.route("/api/projects", methods=["GET"])
def get_projects():
    projects = []
    if os.path.exists(PROJECTS_DIR):
        for project_id in sorted(os.listdir(PROJECTS_DIR), reverse=True):
            project_dir = os.path.join(PROJECTS_DIR, project_id)
            meta_file = os.path.join(project_dir, "_meta.json")
            if os.path.exists(meta_file):
                try:
                    with open(meta_file, "r") as f:
                        meta = json.load(f)
                    projects.append(meta)
                except Exception:
                    pass
    return jsonify({"projects": projects})


@app.route("/api/load-project", methods=["POST"])
def load_project():
    data = request.json
    project_id = data.get("project_id", "")
    room_code = data.get("room_code", "").upper()
    project_dir = os.path.join(PROJECTS_DIR, project_id)
    if not os.path.exists(project_dir):
        return jsonify({"error": "Project not found."}), 404
    output_dir = os.path.join("rooms", room_code)
    if os.path.exists(output_dir):
        shutil.rmtree(output_dir)
    shutil.copytree(project_dir, output_dir)
    meta_file = os.path.join(output_dir, "_meta.json")
    if os.path.exists(meta_file):
        os.remove(meta_file)
    room = get_room(room_code)
    room['files'] = load_room_files(room_code)
    socketio.emit('files_update', {'files': room['files'], 'modified': []}, room=room_code)
    return jsonify({"success": True})


@app.route("/api/delete-project", methods=["POST"])
def delete_project():
    data = request.json
    project_id = data.get("project_id", "")
    project_dir = os.path.join(PROJECTS_DIR, project_id)
    if os.path.exists(project_dir):
        shutil.rmtree(project_dir)
        return jsonify({"success": True})
    return jsonify({"error": "Project not found."}), 404


# ─── Runner ───────────────────────────────────────
@app.route("/api/runner/start", methods=["POST"])
def start_runner():
    data = request.json or {}
    room_code = data.get("room_code", "").upper()
    output_dir = os.path.abspath(os.path.join("rooms", room_code))
    app_file = os.path.join(output_dir, "app.py")

    if not os.path.exists(app_file):
        # Try to find any python file that has app.run in it
        found = None
        for f in os.listdir(output_dir):
            if f.endswith('.py') and not f.startswith('_'):
                fpath = os.path.join(output_dir, f)
                with open(fpath, 'r', encoding='utf-8', errors='ignore') as fh:
                    content = fh.read()
                if 'Flask(' in content and ('app.run' in content or 'flask' in content.lower()):
                    found = fpath
                    break
        if not found:
            return jsonify({"error": "No Flask app file found. Generate a project first!"}), 400
        app_file = found

    stop_runner_for_room(room_code)
    port = find_free_port()

    try:
        with open(app_file, "r", encoding="utf-8", errors="ignore") as f:
            original_content = f.read()

        # Step 1: Remove any existing if __name__ == "__main__" block completely
        content = re.sub(
            r'\nif\s+__name__\s*==\s*["\']__main__["\']\s*:.*',
            '',
            original_content,
            flags=re.DOTALL
        ).rstrip()

        # Step 2: Append a clean, controlled run block
        # Use the output_dir as the Flask root so templates/ and static/ are found
        content += f"""

import os as _os

if __name__ == "__main__":
    _app_dir = _os.path.dirname(_os.path.abspath(__file__))
    app.template_folder = _os.path.join(_app_dir, 'templates')
    app.static_folder = _os.path.join(_app_dir, 'static')
    app.run(host='127.0.0.1', port={port}, debug=False, use_reloader=False)
"""

        # Write the patched content to a temporary runner file
        runner_file = os.path.join(output_dir, "_runner_app.py")
        with open(runner_file, "w", encoding="utf-8") as f:
            f.write(content)

    except Exception as e:
        return jsonify({"error": f"Failed to prepare runner: {str(e)}"}), 500

    # Install requirements if present
    req_file = os.path.join(output_dir, "requirements.txt")
    if os.path.exists(req_file):
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", req_file, "-q"],
                timeout=60,
                capture_output=True
            )
        except Exception:
            pass

    # Always ensure Flask is installed
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "flask", "-q"],
            timeout=30,
            capture_output=True
        )
    except Exception:
        pass

    try:
        env = os.environ.copy()
        env['FLASK_ENV'] = 'production'
        env['PYTHONDONTWRITEBYTECODE'] = '1'

        process = subprocess.Popen(
            [sys.executable, runner_file],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=output_dir,   # CRITICAL: working dir = project folder
            bufsize=1,
            env=env
        )

        runners[room_code] = {'process': process, 'port': port, 'logs': []}

        def stream_logs():
            try:
                for line in iter(process.stdout.readline, ''):
                    line = line.rstrip()
                    if line:
                        runners[room_code]['logs'].append(line)
                        socketio.emit('runner_log', {'log': line}, room=room_code)
            except Exception:
                pass
            socketio.emit('runner_log', {'log': '--- App stopped ---'}, room=room_code)
            socketio.emit('runner_status', {'status': 'stopped', 'port': port, 'url': ''}, room=room_code)
            if room_code in runners:
                del runners[room_code]

        threading.Thread(target=stream_logs, daemon=True).start()

        # Give the app time to start
        import time
        time.sleep(3)

        # Check if process crashed
        if process.poll() is not None:
            return jsonify({"error": "App crashed on startup. Check the runner logs for the error."}), 500

        url = f"http://127.0.0.1:{port}"
        socketio.emit('runner_status', {'status': 'running', 'port': port, 'url': url}, room=room_code)
        return jsonify({"status": "started", "port": port, "url": url})

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/runner/stop", methods=["POST"])
def stop_runner():
    data = request.json or {}
    room_code = data.get("room_code", "").upper()
    stop_runner_for_room(room_code)
    socketio.emit('runner_status', {'status': 'stopped', 'port': 0, 'url': ''}, room=room_code)
    return jsonify({"status": "stopped"})


@app.route("/api/runner/restart", methods=["POST"])
def restart_runner():
    data = request.json or {}
    room_code = data.get("room_code", "").upper()
    stop_runner_for_room(room_code)
    import time
    time.sleep(1)
    return start_runner()


def stop_runner_for_room(room_code):
    if room_code in runners:
        try:
            runners[room_code]['process'].terminate()
            runners[room_code]['process'].wait(timeout=5)
        except Exception:
            try:
                runners[room_code]['process'].kill()
            except Exception:
                pass
        del runners[room_code]


# ─── Code Editor Routes ───────────────────────────
@app.route("/api/run-code", methods=["POST"])
def run_code():
    import tempfile
    data = request.json
    code = data.get("code", "")
    language = data.get("language", "python")
    try:
        if language == "python":
            with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as f:
                f.write(code)
                fname = f.name
            result = subprocess.run([sys.executable, fname], capture_output=True, text=True, timeout=10)
            os.unlink(fname)
            return jsonify({"output": result.stdout, "error": result.stderr, "returncode": result.returncode})
        elif language in ["c", "cpp"]:
            ext = ".c" if language == "c" else ".cpp"
            compiler = "gcc" if language == "c" else "g++"
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False, mode="w") as f:
                f.write(code)
                fname = f.name
            out_exe = fname + ".out"
            cr = subprocess.run([compiler, fname, "-o", out_exe], capture_output=True, text=True)
            if cr.returncode != 0:
                os.unlink(fname)
                return jsonify({"output": "", "error": cr.stderr, "returncode": 1})
            rr = subprocess.run([out_exe], capture_output=True, text=True, timeout=10)
            os.unlink(fname)
            os.unlink(out_exe)
            return jsonify({"output": rr.stdout, "error": rr.stderr, "returncode": rr.returncode})
        elif language == "java":
            with tempfile.TemporaryDirectory() as tmpdir:
                java_file = os.path.join(tmpdir, "Main.java")
                with open(java_file, "w") as f:
                    f.write(code)
                cr = subprocess.run(["javac", java_file], capture_output=True, text=True)
                if cr.returncode != 0:
                    return jsonify({"output": "", "error": cr.stderr, "returncode": 1})
                rr = subprocess.run(["java", "-cp", tmpdir, "Main"], capture_output=True, text=True, timeout=10)
                return jsonify({"output": rr.stdout, "error": rr.stderr, "returncode": rr.returncode})
        elif language == "html":
            return jsonify({"output": "HTML_PREVIEW", "error": "", "returncode": 0, "html": code})
        else:
            return jsonify({"output": "", "error": f"{language} not supported.", "returncode": 1})
    except subprocess.TimeoutExpired:
        return jsonify({"output": "", "error": "Timeout: 10s limit exceeded", "returncode": 1})
    except FileNotFoundError as e:
        return jsonify({"output": "", "error": f"Compiler not found: {str(e)}", "returncode": 1})
    except Exception as e:
        return jsonify({"output": "", "error": str(e), "returncode": 1})


@app.route("/api/fix-code", methods=["POST"])
def fix_code():
    data = request.json
    client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": "Fix the code and explain what was wrong. Return fixed code first, then EXPLANATION: followed by a short explanation."},
            {"role": "user", "content": f"Language: {data.get('language', 'python')}\n\nCode:\n{data.get('code', '')}\n\nError:\n{data.get('error', '')}\n\nFix it."}
        ]
    )
    raw = response.choices[0].message.content
    if "EXPLANATION:" in raw:
        parts = raw.split("EXPLANATION:")
        return jsonify({"fixed_code": parts[0].strip().strip("```").strip(), "explanation": parts[1].strip()})
    return jsonify({"fixed_code": raw.strip().strip("```").strip(), "explanation": "Code has been fixed."})


@app.route("/api/save-editor-file", methods=["POST"])
def save_editor_file():
    data = request.json
    room_code = data.get("room_code", "").upper()
    filename = data.get("filename", "untitled.py")
    code = data.get("code", "")
    output_dir = os.path.join("rooms", room_code) if room_code else "output"
    os.makedirs(output_dir, exist_ok=True)
    safe_rel = filename.replace("\\", "/")
    filepath = os.path.join(output_dir, safe_rel)
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(code)
    if room_code and room_code in rooms:
        rooms[room_code]['files'] = load_room_files(room_code)
        socketio.emit('files_update', {
            'files': rooms[room_code]['files'],
            'modified': [safe_rel]
        }, room=room_code)
    return jsonify({"status": "saved", "path": filepath})


if __name__ == "__main__":
    os.makedirs("rooms", exist_ok=True)
    print("\n  Autonomous Coding Partner is running!")
    print("  Open your browser at: http://127.0.0.1:8080\n")
    socketio.run(app, debug=False, port=8080)
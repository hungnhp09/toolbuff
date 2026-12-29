from flask import Flask, jsonify, request
from flask_cors import CORS
import subprocess
import threading
import json
import os
import time

app = Flask(__name__)
CORS(app)  # Cho phép web ở domain khác (Vercel/GitHub Pages) gọi API này

STATE_FILE = "tik_state.json"
LIST_FILE = "tt.txt"
bot_process = None
bot_lock = threading.Lock()

@app.route("/api/status", methods=["GET"])
def get_status():
    """Trả về trạng thái chạy của tool và danh sách mục tiêu từ tik_state.json"""
    global bot_process
    is_running = bot_process is not None and bot_process.poll() is None

    tasks = []
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                tasks = list(raw.values())
        except Exception:
            pass

    return jsonify({
        "running": is_running,
        "tasks": tasks,
        "server_time": time.time()
    })

@app.route("/api/start", methods=["POST"])
def start_tool():
    """Khởi động tik.py ở chế độ --plain (không dùng bảng Rich) để chạy ngầm"""
    global bot_process
    data = request.get_json() or {}
    mode = data.get("mode", "auto")
    web = data.get("web", "all")

    with bot_lock:
        if bot_process is not None and bot_process.poll() is None:
            return jsonify({"ok": False, "message": "Tool đang chạy rồi!"})

        # Gọi tik.py kèm cờ --plain để không kẹt giao diện CMD
        cmd = ["python3", "tik.py", "--plain", "-m", mode, "--web", web]
        bot_process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
    return jsonify({"ok": True, "message": "Đã bật tool thành công!"})

@app.route("/api/stop", methods=["POST"])
def stop_tool():
    """Dừng tiến trình tik.py"""
    global bot_process
    with bot_lock:
        if bot_process is not None and bot_process.poll() is None:
            bot_process.terminate()
            bot_process.wait(timeout=5)
            return jsonify({"ok": True, "message": "Đã dừng tool."})
    return jsonify({"ok": False, "message": "Tool chưa chạy."})

@app.route("/api/add", methods=["POST"])
def add_target():
    """Thêm username/link mới vào tt.txt (tik.py tự quét lại mỗi 10s)"""
    data = request.get_json() or {}
    target = (data.get("target") or "").strip()
    if not target:
        return jsonify({"ok": False, "message": "Chưa nhập username hoặc link!"})

    with open(LIST_FILE, "a", encoding="utf-8") as f:
        f.write(f"\n{target}")
    return jsonify({"ok": True, "message": f"Đã thêm {target} vào {LIST_FILE} (tool sẽ tự nhận trong 10s)"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
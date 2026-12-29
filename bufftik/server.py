from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import subprocess
import sys
import threading
import json
import os
import re
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

STATE_FILE = os.path.join(BASE_DIR, "tik_state.json")
LIST_FILE = os.path.join(BASE_DIR, "tt.txt")
TIK_SCRIPT = os.path.join(BASE_DIR, "tik.py")
bot_process = None
bot_lock = threading.Lock()
file_lock = threading.Lock()


def reset_session_files():
    """Xóa danh sách và trạng thái cũ khi khởi động server để bảng luôn trống cho tới khi người dùng dán mục tiêu mới."""
    with file_lock:
        with open(LIST_FILE, "w", encoding="utf-8") as f:
            f.write("")
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write("{}")


def split_entry_prefix(raw: str):
    s = (raw or "").strip()
    m = re.match(r"^(follow|like|likes|view|views|both|all)\s*[:|]\s*(.+)$", s, re.I)
    if not m:
        return None, s
    tag = m.group(1).lower()
    if tag == "likes":
        tag = "like"
    elif tag == "views":
        tag = "view"
    elif tag == "all":
        tag = "both"
    return tag, m.group(2).strip()


def clean_username(v: str) -> str:
    _, v = split_entry_prefix(v)
    v = re.sub(r"^https?://(www\.|m\.)?tiktok\.com/@?", "", v, flags=re.I)
    return v.split("?")[0].split("/")[0].lstrip("@").strip()


def extract_video_id(v: str) -> str:
    _, v = split_entry_prefix(v)
    m = re.search(r"/(?:video|photo)/(\d+)", v) or re.search(r"[?&](?:aweme_id|video_id)=(\d+)", v)
    if m:
        return m.group(1)
    return v if v.isdigit() and len(v) >= 10 else ""


def parse_entry(raw: str) -> dict:
    prefix, cleaned = split_entry_prefix(raw)
    low = cleaned.lower()
    vid = extract_video_id(cleaned)
    is_vid = bool(
        vid
        or re.search(r"/(?:video|photo)/", low)
        or "vt.tiktok.com" in low
        or "vm.tiktok.com" in low
    )

    if prefix in ("follow", "like", "view"):
        kind = prefix
    elif is_vid:
        kind = "like"
    else:
        kind = "follow"

    if kind == "follow":
        uname = clean_username(cleaned)
        tid = f"follow:{uname.lower()}"
    else:
        uname = clean_username(cleaned) if "tiktok.com/@" in low else ""
        tid = f"{kind}:{vid or cleaned.strip().lower()}"

    return {
        "raw": raw.strip(),
        "cleaned": cleaned.strip(),
        "kind": kind,
        "username": uname,
        "aweme_id": vid,
        "target_id": tid,
    }


def normalize_raw(s: str) -> str:
    return (s or "").strip().rstrip("/").lstrip("@").lower()


def row_matches_entry(row: dict, info: dict) -> bool:
    if not isinstance(row, dict):
        return False
    if row.get("target_id") and row.get("target_id") == info["target_id"]:
        return True
    if normalize_raw(row.get("raw", "")) == normalize_raw(info["raw"]):
        return True
    if normalize_raw(row.get("raw", "")) == normalize_raw(info["cleaned"]):
        return True
    if info["kind"] == "follow" and info["username"]:
        if (row.get("username") or "").lstrip("@").lower() == info["username"].lower():
            return True
    if info["aweme_id"] and str(row.get("aweme_id") or "") == info["aweme_id"]:
        return True
    return False


def read_active_entries() -> list[str]:
    if not os.path.exists(LIST_FILE):
        return []
    items = []
    seen = set()
    with file_lock:
        try:
            with open(LIST_FILE, "r", encoding="utf-8-sig") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    key = normalize_raw(s)
                    if key not in seen:
                        seen.add(key)
                        items.append(s)
        except Exception:
            pass
    return items


@app.after_request
def add_private_network_headers(response):
    """Cho phép trang HTTPS (như https://nhphuhung.cv) gọi về http://localhost:5000 trên Chrome/Edge (CORS-PNA)."""
    response.headers["Access-Control-Allow-Origin"] = request.headers.get("Origin", "*")
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


@app.route("/", methods=["GET"])
def serve_index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/status", methods=["GET"])
def get_status():
    """Chỉ trả về các mục tiêu người dùng đã dán/thêm vào danh sách hiện tại (không hiện mục tiêu cũ)."""
    global bot_process
    is_running = bot_process is not None and bot_process.poll() is None

    entries = read_active_entries()
    if not entries:
        return jsonify({
            "running": is_running,
            "tasks": [],
            "server_time": time.time()
        })

    state_rows = []
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                raw_state = json.load(f)
                if isinstance(raw_state, dict):
                    state_rows = list(raw_state.values())
                elif isinstance(raw_state, list):
                    state_rows = raw_state
        except Exception:
            state_rows = []

    tasks = []
    used_indices = set()
    for entry in entries:
        info = parse_entry(entry)
        matched = []
        for idx, row in enumerate(state_rows):
            if idx in used_indices:
                continue
            if row_matches_entry(row, info):
                matched.append(row)
                used_indices.add(idx)

        if matched:
            tasks.extend(matched)
        else:
            # Hiển thị ngay mục tiêu vừa dán dù tool chưa kịp chạy hoặc đang chờ bật
            tasks.append({
                "target_id": info["target_id"],
                "provider": "Chờ chạy",
                "kind": info["kind"],
                "raw": info["raw"],
                "username": info["username"],
                "aweme_id": info["aweme_id"],
                "base_fl": None,
                "cur_fl": None,
                "real_total": 0,
                "api_total": 0,
                "last_real": 0,
                "last_api": 0,
                "ok": 0,
                "ready_at": 0,
                "note": "Mới thêm",
            })

    return jsonify({
        "running": is_running,
        "tasks": tasks,
        "server_time": time.time()
    })


@app.route("/api/start", methods=["POST"])
def start_tool():
    """Khởi động tik.py ở chế độ --plain (không dùng bảng Rich) để chạy ngầm"""
    global bot_process
    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "auto")
    web = data.get("web", "all")

    if not read_active_entries():
        return jsonify({"ok": False, "message": "Hãy dán username hoặc link vào danh sách trước khi bật tool!"})

    with bot_lock:
        if bot_process is not None and bot_process.poll() is None:
            return jsonify({"ok": False, "message": "Tool đang chạy rồi!"})

        cmd = [sys.executable, TIK_SCRIPT, "--plain", "-m", mode, "--web", web]
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        bot_process = subprocess.Popen(
            cmd,
            cwd=BASE_DIR,
            env=env,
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
            try:
                bot_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bot_process.kill()
            return jsonify({"ok": True, "message": "Đã dừng tool."})
    return jsonify({"ok": False, "message": "Tool chưa chạy."})


@app.route("/api/add", methods=["POST"])
def add_target():
    """Thêm username/link mới vào tt.txt và hiện ngay trên bảng"""
    data = request.get_json(silent=True) or {}
    target = (data.get("target") or "").strip()
    if not target:
        return jsonify({"ok": False, "message": "Chưa nhập username hoặc link!"})

    existing = read_active_entries()
    existing_keys = {normalize_raw(x) for x in existing}
    info = parse_entry(target)

    if normalize_raw(target) in existing_keys:
        return jsonify({"ok": True, "message": f"Mục tiêu {target} đã có sẵn trong danh sách!"})

    with file_lock:
        # Xóa cache cũ của riêng mục tiêu này trong tik_state.json (nếu từng có từ phiên trước) để tính số mới
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    raw_state = json.load(f)
                if isinstance(raw_state, dict):
                    cleaned_state = {
                        k: v for k, v in raw_state.items()
                        if not row_matches_entry(v, info)
                    }
                    if len(cleaned_state) != len(raw_state):
                        with open(STATE_FILE, "w", encoding="utf-8") as wf:
                            json.dump(cleaned_state, wf, ensure_ascii=False)
            except Exception:
                pass

        needs_newline = False
        if os.path.exists(LIST_FILE) and os.path.getsize(LIST_FILE) > 0:
            with open(LIST_FILE, "rb") as rf:
                rf.seek(-1, os.SEEK_END)
                needs_newline = rf.read(1) not in (b"\n", b"\r")

        with open(LIST_FILE, "a", encoding="utf-8") as f:
            if needs_newline:
                f.write("\n")
            f.write(f"{target}\n")

    return jsonify({"ok": True, "message": f"Đã thêm {target} vào danh sách!"})


@app.route("/api/remove", methods=["POST"])
def remove_target():
    """Xóa 1 mục tiêu khỏi danh sách theo dõi"""
    data = request.get_json(silent=True) or {}
    target = (data.get("target") or "").strip()
    target_id = (data.get("target_id") or "").strip()
    if not target and not target_id:
        return jsonify({"ok": False, "message": "Thiếu thông tin mục tiêu cần xóa!"})

    entries = read_active_entries()
    kept = []
    removed_infos = []
    for entry in entries:
        info = parse_entry(entry)
        if (
            (target and normalize_raw(entry) == normalize_raw(target))
            or (target and normalize_raw(info["username"]) == normalize_raw(target))
            or (target_id and info["target_id"] == target_id)
        ):
            removed_infos.append(info)
        else:
            kept.append(entry)

    with file_lock:
        with open(LIST_FILE, "w", encoding="utf-8") as f:
            if kept:
                f.write("\n".join(kept) + "\n")
            else:
                f.write("")

        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    raw_state = json.load(f)
                if isinstance(raw_state, dict):
                    cleaned_state = {
                        k: v for k, v in raw_state.items()
                        if not any(row_matches_entry(v, inf) for inf in removed_infos)
                        and (not target_id or v.get("target_id") != target_id)
                    }
                    with open(STATE_FILE, "w", encoding="utf-8") as wf:
                        json.dump(cleaned_state, wf, ensure_ascii=False)
            except Exception:
                pass

    return jsonify({"ok": True, "message": "Đã xóa mục tiêu khỏi danh sách."})


@app.route("/api/clear", methods=["POST"])
def clear_targets():
    """Xóa toàn bộ danh sách mục tiêu"""
    reset_session_files()
    return jsonify({"ok": True, "message": "Đã làm trống toàn bộ danh sách mục tiêu."})


if __name__ == "__main__":
    reset_session_files()
    app.run(host="0.0.0.0", port=5000)

"""Bounded, display-only native write receipts. Never route a room from tool arguments."""
from contextlib import contextmanager
import json
import socket
import threading
import uuid

from worker_matrix_raw import require_unencrypted_room

try:
    from run_file_activity import FileActivity
    from runtime_control import task_run_id
except ImportError:
    FileActivity = None


@contextmanager
def file_progress(client, request, check):
    event = request.get("event") or {}
    room = event.get("room_id")
    if check or not room or not FileActivity or request.get("role") != "worker":
        yield ()
        return
    try:
        reader, writer = socket.socketpair(type=socket.SOCK_DGRAM)
    except OSError:
        yield ()
        return
    identity = request.get("identity") or {}
    run_id = (task_run_id(identity["team_id"], identity["task_id"], identity["generation"])
              if all(k in identity for k in ("team_id", "task_id", "generation"))
              else "opencode:" + uuid.uuid4().hex)
    with writer:
        writer.setblocking(False)
        reader.settimeout(0.15)
        request["progressFd"] = writer.fileno()
        stopped = threading.Event()
        thread = threading.Thread(target=drain, args=(reader, stopped, client, room, run_id), daemon=True)
        thread.start()
        try:
            yield (writer.fileno(),)
        finally:
            request.pop("progressFd", None)
            stopped.set()
            thread.join(timeout=0.4)


def drain(reader, stopped, client, room, run_id):
    # A slow Matrix acknowledgement may outlive the native process. Drain
    # already queued receipts before releasing the read end.
    with reader:
        consume(reader, stopped, client, room, run_id)


def consume(reader, stopped, client, room, run_id):
    calls = {}
    files = FileActivity()
    while True:
        try:
            packet = reader.recv(8192)
        except socket.timeout:
            if stopped.is_set():
                return
            continue
        except OSError:
            return
        try:
            row = json.loads(packet)
            key, name, status = row["id"], row["name"], row["status"]
            if name not in ("write", "edit", "shell") or status not in ("running", "failed", "succeeded"):
                continue
            if not isinstance(key, str) or not key or len(key) > 512 or not isinstance(row["time"], int):
                continue
            if name == "shell":
                if status != "succeeded" or not isinstance(row.get("paths"), list):
                    continue
                targets = files.snapshots(row["paths"], row["directory"])
                if not targets:
                    continue
                previous = None
                block = dict(type="tool_call", tool_call_id=key, tool_name=name, status=status,
                             started_at=row["started"], finished_at=row["time"], arguments={}, file_activity=targets[0])
                if len(targets) > 1:
                    block["additional_files"] = targets[1:]
            elif status == "running":
                if key in calls:
                    continue
                info = files.snapshot(row["path"], row["directory"])
                if not info:
                    continue
                previous = None
                block = dict(type="tool_call", tool_call_id=key, tool_name=name, status=status,
                             started_at=row["time"], file_activity=info, arguments={"path": info["path"]})
            else:
                if key not in calls:
                    continue
                previous, original = calls.pop(key)
                block = dict(original, status=status, finished_at=row["time"])
            content = {"msgtype": "m.notice", "body": name, "org.agentteams.progress_only": True,
                       "org.agentteams.run": {"version": "1", "run_id": run_id, "blocks": [block]}}
            if previous:
                content = {"msgtype": "m.notice", "body": name, "org.agentteams.progress_only": True,
                           "m.new_content": content, "m.relates_to": {"rel_type": "m.replace", "event_id": previous}}
            require_unencrypted_room(client, room)
            sent = client.send_content(room, content, run_id + ":" + key + ":" + status)
            if status == "running" and sent:
                calls[key] = sent, block
        except Exception:
            # A display failure cannot affect tool admission, execution, or recovery.
            continue

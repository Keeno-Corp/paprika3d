"""paprika3d bridge for Unreal Editor 5.x: lets paprika3d's tools play and check the game in Play In Editor, as they do
a three.js page. One JSON request per line on 127.0.0.1, one JSON reply per line ({ id, cmd, ...args } -> { id, ok,
result | error }); the same protocol as the Godot and Unity bridges. PIE is paused at frame 0 (start the editor with
-benchmark -fps=60 for a fixed step); only `step` advances it, counted in editor ticks.

Game contract (optional): an actor tagged paprika_game with Blueprint functions Describe, Observe (each returning a JSON
string), Act(InputJson) and SetState(PartialJson). Key steps reach Act as { key, down }.
"""
import base64
import json
import os
import re
import socket
import tempfile
import time

import unreal

PROTOCOL = 1
DEFAULT_PORT = 47123


def _arg(name, fallback=None):
    m = re.search(r"-%s=(\d+)" % name, unreal.SystemLibrary.get_command_line())
    return int(m.group(1)) if m else fallback


class Bridge:
    def __init__(self, port, seed):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", port))
        self.server.listen(4)
        self.server.setblocking(False)
        self.peers = {}
        self.queue = []
        self.task = None
        self.frame = 0
        self.seed = seed
        self.handle = unreal.register_slate_post_tick_callback(self.tick)
        print("PAPRIKA_BRIDGE_PORT=%d" % self.server.getsockname()[1])
        self.task = self._begin_play()

    # --- the editor, PIE and the game -------------------------------------------------------------------------------
    def world(self):
        return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()

    def level(self):
        return unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)

    def game(self):
        w = self.world()
        if w is None:
            return None
        found = unreal.GameplayStatics.get_all_actors_with_tag(w, "paprika_game")
        return found[0] if found else None

    def call_game(self, fn, *args):
        g = self.game()
        if g is None:
            raise RuntimeError("no actor tagged paprika_game")
        return g.call_method(fn, args) if args else g.call_method(fn)

    def pause(self, on):
        w = self.world()
        if w is not None:
            unreal.GameplayStatics.set_game_paused(w, on)

    def _begin_play(self):
        if self.world() is None:
            self.level().editor_request_begin_play()
        for _ in range(600):
            if self.world() is not None:
                break
            yield
        if self.world() is None:
            raise RuntimeError("Play In Editor did not start")
        unreal.MathLibrary.set_random_stream_seed(unreal.RandomStream(), self.seed)
        self.pause(True)
        self.frame = 0
        return {"frame": 0}

    # --- the socket ---------------------------------------------------------------------------------------------------
    def tick(self, _dt):
        try:
            conn, _ = self.server.accept()
            conn.setblocking(False)
            self.peers[conn] = b""
        except (BlockingIOError, OSError):
            pass
        for conn in list(self.peers):
            try:
                data = conn.recv(65536)
                if not data:
                    raise ConnectionError()
                buf = self.peers[conn] + data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self.queue.append((conn, line.decode("utf-8")))
                self.peers[conn] = buf
            except BlockingIOError:
                pass
            except (ConnectionError, OSError):
                self.peers.pop(conn, None)
        if self.task is not None:
            conn, rid, gen = self.task if isinstance(self.task, tuple) else (None, None, self.task)
            try:
                next(gen)
                return
            except StopIteration as done:
                self.task = None
                if conn is not None:
                    self.reply(conn, rid, True, done.value)
            except Exception as e:  # noqa: BLE001 - every failure goes back to paprika3d as the reply's error
                self.task = None
                if conn is not None:
                    self.reply(conn, rid, False, str(e))
            return
        if self.queue:
            conn, line = self.queue.pop(0)
            self.handle(conn, line)

    def reply(self, conn, rid, ok, value):
        msg = {"id": rid, "ok": ok, ("result" if ok else "error"): value}
        try:
            conn.setblocking(True)
            conn.sendall((json.dumps(msg) + "\n").encode("utf-8"))
            conn.setblocking(False)
        except OSError:
            self.peers.pop(conn, None)

    def handle(self, conn, line):
        rid = None
        try:
            req = json.loads(line)
            rid = req.get("id")
            out = self.run(req.get("cmd"), req)
            if hasattr(out, "__next__"):
                self.task = (conn, rid, out)
            else:
                self.reply(conn, rid, True, out)
        except Exception as e:  # noqa: BLE001
            self.reply(conn, rid, False, str(e))

    # --- commands -----------------------------------------------------------------------------------------------------
    def steps(self, n):
        self.pause(False)
        for _ in range(n):
            yield
        self.pause(True)
        self.frame += n
        return {"frame": self.frame}

    def run(self, cmd, a):
        if cmd == "hello":
            g = self.game()
            return {"protocol": PROTOCOL, "engine": "unreal", "version": unreal.SystemLibrary.get_engine_version(),
                    "project": unreal.Paths.project_dir(), "frame": self.frame, "game": g is not None,
                    "describe": json.loads(self.call_game("Describe")) if g is not None else {},
                    "size": [0, 0], "renderer": unreal.SystemLibrary.get_rendering_detail_mode() if hasattr(unreal.SystemLibrary, "get_rendering_detail_mode") else ""}
        if cmd == "observe":
            return {"frame": self.frame, "state": json.loads(self.call_game("Observe")) if self.game() is not None else self.scene_state()}
        if cmd == "plain":
            try:
                json.loads(self.call_game("Observe"))
                return []
            except ValueError as e:
                return ["Observe is not JSON: %s" % e]
        if cmd == "set_state":
            self.call_game("SetState", json.dumps(a.get("state", {})))
            return {"frame": self.frame}
        if cmd == "act":
            self.call_game("Act", json.dumps(a.get("input", {})))
            return {"frame": self.frame}
        if cmd == "key":
            self.call_game("Act", json.dumps({"key": a.get("name"), "down": bool(a.get("down", True))}))
            return {"frame": self.frame}
        if cmd == "step":
            return self.steps(max(0, int(a.get("frames", 1))))
        if cmd == "capture":
            return self.capture()
        if cmd == "scene":
            return self.scene_list()
        if cmd == "reload":
            return self.reload()
        if cmd == "eval":
            return _jsonable(eval(a.get("code", ""), {"unreal": unreal, "world": self.world(), "game": self.game()}))  # noqa: S307 - paprika3d's eval tool, on the user's own machine
        if cmd in ("stats", "perf"):
            return self.perf(int(a.get("frames", 0 if cmd == "stats" else 120)))
        if cmd == "logs":
            return {"errors": [], "lines": []}
        if cmd == "quit":
            unreal.SystemLibrary.quit_editor()
            return {}
        raise RuntimeError('unknown cmd "%s"' % cmd)

    def reload(self):
        self.level().editor_request_end_play()
        for _ in range(600):
            if self.world() is None:
                break
            yield
        return (yield from self._begin_play())

    def capture(self):
        path = os.path.join(tempfile.gettempdir(), "paprika3d-unreal-%d.png" % os.getpid())
        if os.path.exists(path):
            os.remove(path)
        unreal.AutomationLibrary.take_high_res_screenshot(1280, 720, path)
        for _ in range(300):
            if os.path.exists(path) and os.path.getsize(path) > 0:
                break
            yield
        time.sleep(0.05)
        with open(path, "rb") as f:
            png = base64.b64encode(f.read()).decode("ascii")
        return {"frame": self.frame, "width": 1280, "height": 720, "png": png}

    def perf(self, n):
        t0 = time.perf_counter()
        if n:
            yield from self.steps(n)
        w = self.world()
        return {"frame": self.frame, "frames": n, "wall_ms_per_frame": (time.perf_counter() - t0) * 1000 / max(n, 1),
                "objects": len(unreal.GameplayStatics.get_all_actors_of_class(w, unreal.Actor)) if w else 0}

    def scene_state(self):
        w = self.world()
        out = {}
        if w is None:
            return out
        for actor in unreal.GameplayStatics.get_all_actors_of_class(w, unreal.Actor)[:64]:
            p = actor.get_actor_location()
            out[actor.get_name()] = {"x": round(p.x, 3), "y": round(p.y, 3), "z": round(p.z, 3), "visible": not actor.is_hidden_ed()}
        return out

    def scene_list(self):
        w = self.world()
        items = []
        if w is None:
            return {"items": items}
        pc = unreal.GameplayStatics.get_player_controller(w, 0)
        for actor in unreal.GameplayStatics.get_all_actors_of_class(w, unreal.StaticMeshActor)[:200]:
            where = ""
            if pc is not None:
                ok, at = unreal.GameplayStatics.project_world_to_screen(pc, actor.get_actor_location())
                where = "" if ok else "behind the camera or outside the view"
            items.append({"name": actor.get_name(), "type": "StaticMeshActor", "where": where})
        return {"items": items, "camera": "player" if pc is not None else "none"}


def _jsonable(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, unreal.Vector):
        return {"x": v.x, "y": v.y, "z": v.z}
    return str(v)


_bridge = None


def start_if_asked():
    global _bridge
    port = _arg("paprikaPort")
    if port is None and os.environ.get("PAPRIKA3D_BRIDGE_PORT"):
        port = int(os.environ["PAPRIKA3D_BRIDGE_PORT"])
    if port is None or _bridge is not None:
        return
    _bridge = Bridge(port, _arg("paprikaSeed", 1))

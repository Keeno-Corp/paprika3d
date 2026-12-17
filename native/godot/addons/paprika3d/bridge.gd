# paprika3d bridge for Godot 4.5+: an autoload that lets paprika3d's tools play and check a game, as they do a three.js
# page. Dormant unless the game is started with `-- --paprika-port=N` (0 picks a free port) or PAPRIKA3D_BRIDGE_PORT.
# One JSON request per line on 127.0.0.1, one JSON reply per line: { id, cmd, ...args } -> { id, ok, result | error }.
# The tree is paused at frame 0; only `step` advances it, on the fixed 60 Hz clock `--fixed-fps 60` gives.
# Game contract (optional): a node in group "paprika_game" with describe(), observe(), act(input) and set_state(partial),
# each taking and returning Dictionaries of plain JSON values.
extends Node

const PROTOCOL := 1

var _server := TCPServer.new()
var _peers: Array[StreamPeerTCP] = []
var _buffers := {}
var _queue: Array = []
var _busy := false
var _frame := 0
var _seed := 1
var _held := {}
var _logger: _Log


class _Log extends Logger:
	var mutex := Mutex.new()
	var errors: PackedStringArray = []
	var lines: PackedStringArray = []

	func _log_error(function: String, file: String, line: int, code: String, rationale: String, _editor_notify: bool, error_type: int, _backtraces: Array[ScriptBacktrace]) -> void:
		var kind := "WARNING" if error_type == ERROR_TYPE_WARNING else "ERROR"
		var text := "%s: %s (%s:%d %s)" % [kind, rationale if rationale != "" else code, file, line, function]
		mutex.lock()
		if error_type == ERROR_TYPE_WARNING: lines.append(text)
		else: errors.append(text)
		mutex.unlock()

	func _log_message(message: String, error: bool) -> void:
		mutex.lock()
		if error: errors.append(message.strip_edges())
		else: lines.append(message.strip_edges())
		mutex.unlock()

	func take() -> Dictionary:
		mutex.lock()
		var out := { "errors": Array(errors), "lines": Array(lines) }
		errors = []
		lines = []
		mutex.unlock()
		return out


func _ready() -> void:
	var port := -1
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--paprika-port="): port = int(a.get_slice("=", 1))
	if port < 0 and OS.has_environment("PAPRIKA3D_BRIDGE_PORT"): port = int(OS.get_environment("PAPRIKA3D_BRIDGE_PORT"))
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--paprika-seed="): _seed = int(a.get_slice("=", 1))
	if port < 0:
		set_process(false)
		return
	process_mode = Node.PROCESS_MODE_ALWAYS
	_logger = _Log.new()
	OS.add_logger(_logger)
	if _server.listen(port, "127.0.0.1") != OK:
		push_error("paprika3d bridge: cannot listen on 127.0.0.1:%d" % port)
		return
	seed(_seed)
	get_tree().paused = true
	print("PAPRIKA_BRIDGE_PORT=%d" % _server.get_local_port())


func _process(_delta: float) -> void:
	while _server.is_connection_available():
		var p := _server.take_connection()
		_peers.append(p)
		_buffers[p] = PackedByteArray()
	for p in _peers.duplicate():
		p.poll()
		if p.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			_peers.erase(p)
			_buffers.erase(p)
			continue
		var n: int = p.get_available_bytes()
		if n > 0:
			var got: Array = p.get_data(n)
			if got[0] == OK: _buffers[p].append_array(got[1])
			var buf: PackedByteArray = _buffers[p]
			var at := buf.find(10)
			while at >= 0:
				_queue.append([p, buf.slice(0, at).get_string_from_utf8()])
				buf = buf.slice(at + 1)
				at = buf.find(10)
			_buffers[p] = buf
	if not _busy and _queue.size() > 0:
		var next: Array = _queue.pop_front()
		_handle(next[0], next[1])


func _handle(peer: StreamPeerTCP, line: String) -> void:
	_busy = true
	var req = JSON.parse_string(line)
	var id = req.get("id") if req is Dictionary else null
	var reply := { "id": id }
	if not (req is Dictionary) or not (req.get("cmd") is String):
		reply.ok = false
		reply.error = "a request is one JSON object with a cmd"
	else:
		var r = await _run(req.cmd, req)
		if r is Dictionary and r.has("__error"):
			reply.ok = false
			reply.error = r.__error
		else:
			reply.ok = true
			reply.result = r
	if peer.get_status() == StreamPeerTCP.STATUS_CONNECTED:
		peer.put_data((JSON.stringify(reply) + "\n").to_utf8_buffer())
	_busy = false


func _err(text: String) -> Dictionary:
	return { "__error": text }


func _game() -> Node:
	var g := get_tree().get_first_node_in_group("paprika_game")
	if g == null:
		var cs := get_tree().current_scene
		if cs != null and cs.has_method("observe"): g = cs
	return g


func _run(cmd: String, a: Dictionary):
	match cmd:
		"hello":
			var g := _game()
			var v := Engine.get_version_info()
			return { "protocol": PROTOCOL, "engine": "godot", "version": "%d.%d.%d" % [v.major, v.minor, v.patch],
				"project": ProjectSettings.globalize_path("res://"), "frame": _frame, "game": g != null,
				"describe": g.describe() if g != null and g.has_method("describe") else {},
				"size": [get_viewport().get_visible_rect().size.x, get_viewport().get_visible_rect().size.y],
				"renderer": RenderingServer.get_current_rendering_method() + " on " + RenderingServer.get_video_adapter_name() }
		"observe":
			var g := _game()
			return { "frame": _frame, "state": _jsonable(g.observe()) if g != null else _scene_state() }
		"plain":
			var g := _game()
			if g == null: return _err("no node in group paprika_game")
			var bad: Array = []
			_plain(g.observe(), "", bad)
			return bad.slice(0, 5)
		"set_state":
			var g := _game()
			if g == null or not g.has_method("set_state"): return _err("set_state needs a node in group paprika_game with set_state(partial)")
			g.set_state(a.get("state", {}))
			return { "frame": _frame }
		"act":
			var g := _game()
			if g != null and g.has_method("act"):
				g.act(a.get("input", {}))
			elif a.get("input", {}).has("action"):
				var name: String = a.input.action
				if not InputMap.has_action(name): return _err("no input action \"%s\" in the project's Input Map, and no paprika_game node with act()" % name)
				if a.input.get("down", true): Input.action_press(name)
				else: Input.action_release(name)
			else:
				return _err("act needs a paprika_game node with act(input), or { action } naming an Input Map action")
			return { "frame": _frame }
		"key":
			var code := OS.find_keycode_from_string(String(a.get("name", "")))
			if code == KEY_NONE: return _err("no Godot key named \"%s\"" % a.get("name", ""))
			var ev := InputEventKey.new()
			ev.keycode = code
			ev.physical_keycode = code
			ev.pressed = bool(a.get("down", true))
			if ev.pressed: _held[code] = true
			else: _held.erase(code)
			Input.parse_input_event(ev)
			return { "frame": _frame }
		"step":
			var n := int(a.get("frames", 1))
			if n < 1: return { "frame": _frame }
			get_tree().paused = false
			for i in n:
				await get_tree().process_frame
			get_tree().paused = true
			_frame += n
			return { "frame": _frame }
		"capture":
			await RenderingServer.frame_post_draw
			var img := get_viewport().get_texture().get_image()
			if img == null or img.is_empty(): return _err("the viewport drew nothing to capture (a --headless run has no renderer)")
			return { "frame": _frame, "width": img.get_width(), "height": img.get_height(), "png": Marshalls.raw_to_base64(img.save_png_to_buffer()) }
		"scene":
			return _scene_list()
		"reload":
			for code in _held.keys():
				var up := InputEventKey.new()
				up.keycode = code
				up.physical_keycode = code
				up.pressed = false
				Input.parse_input_event(up)
			_held.clear()
			for action in InputMap.get_actions(): Input.action_release(action)
			seed(_seed)
			get_tree().reload_current_scene()
			await get_tree().process_frame
			await get_tree().process_frame
			seed(_seed)
			_frame = 0
			return { "frame": 0 }
		"eval":
			var e := Expression.new()
			if e.parse(String(a.get("code", ""))) != OK: return _err(e.get_error_text())
			var base: Node = get_tree().current_scene if get_tree().current_scene != null else self
			var v = e.execute([], base, false)
			if e.has_execute_failed(): return _err(e.get_error_text())
			return _jsonable(v)
		"stats":
			return _stats()
		"perf":
			var n := clampi(int(a.get("frames", 120)), 1, 3600)
			var proc := 0.0
			var phys := 0.0
			var worst := 0.0
			var t0 := Time.get_ticks_usec()
			get_tree().paused = false
			for i in n:
				await get_tree().process_frame
				var p := Performance.get_monitor(Performance.TIME_PROCESS) * 1000.0
				proc += p
				phys += Performance.get_monitor(Performance.TIME_PHYSICS_PROCESS) * 1000.0
				worst = maxf(worst, p)
			get_tree().paused = true
			_frame += n
			var s := _stats()
			s.merge({ "frames": n, "wall_ms_per_frame": (Time.get_ticks_usec() - t0) / 1000.0 / n, "process_ms": proc / n, "physics_ms": phys / n, "worst_process_ms": worst })
			return s
		"logs":
			return _logger.take() if _logger != null else { "errors": [], "lines": [] }
		"quit":
			get_tree().quit()
			return {}
	return _err("unknown cmd \"%s\"" % cmd)


func _stats() -> Dictionary:
	return { "frame": _frame,
		"draw_calls": Performance.get_monitor(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME),
		"primitives": Performance.get_monitor(Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME),
		"objects": Performance.get_monitor(Performance.RENDER_TOTAL_OBJECTS_IN_FRAME),
		"nodes": Performance.get_monitor(Performance.OBJECT_NODE_COUNT),
		"video_mb": Performance.get_monitor(Performance.RENDER_VIDEO_MEM_USED) / 1048576.0,
		"static_mb": Performance.get_monitor(Performance.MEMORY_STATIC) / 1048576.0 }


# observe() for a game with no paprika_game node: each named 2D or 3D node's position, up to 64
func _scene_state() -> Dictionary:
	var out := {}
	var cs := get_tree().current_scene
	if cs == null: return out
	var stack: Array[Node] = [cs]
	while stack.size() > 0 and out.size() < 64:
		var n: Node = stack.pop_front()
		if n is Node3D:
			var p: Vector3 = n.global_position
			out[_key(cs, n)] = { "x": snappedf(p.x, 0.001), "y": snappedf(p.y, 0.001), "z": snappedf(p.z, 0.001), "visible": n.is_visible_in_tree() }
		elif n is Node2D:
			var q: Vector2 = n.global_position
			out[_key(cs, n)] = { "x": snappedf(q.x, 0.001), "y": snappedf(q.y, 0.001), "visible": n.is_visible_in_tree() }
		stack.append_array(n.get_children())
	return out


func _key(cs: Node, n: Node) -> String:
	return String(n.name) if n == cs else str(cs.get_path_to(n))


# what a look reports: each drawn node, where it is on screen, and why one is not
func _scene_list() -> Dictionary:
	var vp := get_viewport()
	var rect := vp.get_visible_rect()
	var cam := vp.get_camera_3d()
	var items: Array = []
	var cs := get_tree().current_scene
	if cs == null: return { "items": items }
	var stack: Array[Node] = [cs]
	while stack.size() > 0 and items.size() < 200:
		var n: Node = stack.pop_front()
		stack.append_array(n.get_children())
		var where := ""
		if n is VisualInstance3D:
			var p: Vector3 = n.global_position
			if not n.is_visible_in_tree(): where = "hidden"
			elif cam == null: where = "no Camera3D"
			elif cam.is_position_behind(p): where = "behind the camera"
			elif not rect.has_point(cam.unproject_position(p)): where = "outside the view"
			var aabb: AABB = n.get_aabb()
			items.append({ "name": _key(cs, n), "type": n.get_class(), "where": where, "size": snappedf(aabb.size.length() * n.global_transform.basis.get_scale().length() / sqrt(3.0), 0.001) })
		elif n is CanvasItem and (n is Sprite2D or n is Polygon2D or n is TileMapLayer or n is Control or n is AnimatedSprite2D or n is MeshInstance2D):
			if not n.is_visible_in_tree(): where = "hidden"
			elif not rect.has_point(n.get_global_transform_with_canvas().origin): where = "outside the view"
			items.append({ "name": _key(cs, n), "type": n.get_class(), "where": where })
	return { "items": items, "camera": "3d" if cam != null else ("2d" if vp.get_camera_2d() != null else "none") }


func _plain(v, path: String, bad: Array) -> void:
	match typeof(v):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_STRING, TYPE_STRING_NAME: pass
		TYPE_FLOAT:
			if is_nan(v) or is_inf(v): bad.append("%s is %s" % [path, v])
		TYPE_ARRAY:
			for i in v.size(): _plain(v[i], "%s.%d" % [path, i] if path != "" else str(i), bad)
		TYPE_DICTIONARY:
			for k in v.keys(): _plain(v[k], "%s.%s" % [path, k] if path != "" else str(k), bad)
		_:
			bad.append("%s is a %s" % [path, type_string(typeof(v))])


# a Variant as JSON: vectors as { x, y[, z] }, colours as hex, other non-JSON types as their text
func _jsonable(v):
	match typeof(v):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_FLOAT, TYPE_STRING: return v
		TYPE_STRING_NAME, TYPE_NODE_PATH: return str(v)
		TYPE_VECTOR2, TYPE_VECTOR2I: return { "x": v.x, "y": v.y }
		TYPE_VECTOR3, TYPE_VECTOR3I: return { "x": v.x, "y": v.y, "z": v.z }
		TYPE_COLOR: return "#" + v.to_html()
		TYPE_ARRAY, TYPE_PACKED_FLOAT32_ARRAY, TYPE_PACKED_INT32_ARRAY, TYPE_PACKED_STRING_ARRAY, TYPE_PACKED_VECTOR2_ARRAY, TYPE_PACKED_VECTOR3_ARRAY:
			return Array(v).map(func(x): return _jsonable(x))
		TYPE_DICTIONARY:
			var o := {}
			for k in v.keys(): o[str(k)] = _jsonable(v[k])
			return o
		TYPE_OBJECT:
			return str(v)
	return var_to_str(v)

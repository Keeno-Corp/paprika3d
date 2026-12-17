// paprika3d bridge for Unity 6: lets paprika3d's tools play and check the game in the editor's Play mode, as they do a
// three.js page. One JSON request per line on 127.0.0.1, one JSON reply per line ({ id, cmd, ...args } -> { id, ok,
// result | error }); the same protocol as the Godot and Unreal bridges. Play mode is paused at frame 0 with
// Time.captureFramerate = 60 and a seeded UnityEngine.Random; only `step` advances it, one EditorApplication.Step() a frame.
// Listens when the editor was started with -paprikaPort N (0 picks a port, printed as PAPRIKA_BRIDGE_PORT=N), on
// PAPRIKA3D_BRIDGE_PORT, or on 47123 in any editor's Play mode. Player builds are not bridged yet.
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using UnityEngine;
using UnityEngine.SceneManagement;
#if UNITY_EDITOR
using UnityEditor;
using UnityEditor.SceneManagement;
#endif
#if PAPRIKA_INPUT_SYSTEM
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.LowLevel;
#endif

namespace Paprika3D
{
    public sealed class PaprikaBridge : MonoBehaviour
    {
        const int Protocol = 1;
        static PaprikaBridge instance;

        TcpListener listener;
        readonly ConcurrentQueue<KeyValuePair<NetworkStream, string>> inbox = new ConcurrentQueue<KeyValuePair<NetworkStream, string>>();
        readonly object logLock = new object();
        readonly List<string> errors = new List<string>(), lines = new List<string>();
        readonly HashSet<string> held = new HashSet<string>();
        int frame, seed = 1;
        // a request still running across frames: step, reload and perf
        Func<bool> pending;
        Action finish;
        bool busy;

        static int Arg(string name, int fallback)
        {
            var args = Environment.GetCommandLineArgs();
            int at = Array.IndexOf(args, name);
            return at >= 0 && at + 1 < args.Length && int.TryParse(args[at + 1], out var v) ? v : fallback;
        }

#if UNITY_EDITOR
        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        static void Boot()
        {
            if (instance != null) return;
            int port = Arg("-paprikaPort", -1);
            if (port < 0 && int.TryParse(Environment.GetEnvironmentVariable("PAPRIKA3D_BRIDGE_PORT"), out var p)) port = p;
            if (port < 0) port = 47123;
            var go = new GameObject("PaprikaBridge") { hideFlags = HideFlags.HideInHierarchy };
            DontDestroyOnLoad(go);
            instance = go.AddComponent<PaprikaBridge>();
            instance.seed = Arg("-paprikaSeed", 1);
            instance.Listen(port);
        }
#endif

        void Listen(int port)
        {
            try { listener = new TcpListener(IPAddress.Loopback, port); listener.Start(); }
            catch (SocketException e) { Debug.LogWarning("paprika3d bridge: cannot listen on 127.0.0.1:" + port + ": " + e.Message); Destroy(gameObject); return; }
            Application.logMessageReceivedThreaded += OnLog;
            Time.captureFramerate = 60;
            UnityEngine.Random.InitState(seed);
            new Thread(Accept) { IsBackground = true }.Start();
#if UNITY_EDITOR
            EditorApplication.isPaused = true;
            EditorApplication.update += Pump;
            EditorApplication.playModeStateChanged += s => { if (s == PlayModeStateChange.ExitingPlayMode) Stop(); };
#endif
            Debug.Log("PAPRIKA_BRIDGE_PORT=" + ((IPEndPoint)listener.LocalEndpoint).Port);
        }

        void Stop()
        {
#if UNITY_EDITOR
            EditorApplication.update -= Pump;
#endif
            Application.logMessageReceivedThreaded -= OnLog;
            try { listener?.Stop(); } catch (SocketException) { }
            instance = null;
        }

        void OnDestroy() { if (instance == this) Stop(); }

        void OnLog(string message, string stack, LogType type)
        {
            if (message.StartsWith("PAPRIKA_BRIDGE_PORT=", StringComparison.Ordinal)) return;
            lock (logLock)
            {
                var list = type == LogType.Error || type == LogType.Exception || type == LogType.Assert ? errors : lines;
                list.Add(type == LogType.Exception ? message + " " + stack.Split('\n').FirstOrDefault() : message);
                if (list.Count > 200) list.RemoveRange(0, 100);
            }
        }

        void Accept()
        {
            while (true)
            {
                TcpClient client;
                try { client = listener.AcceptTcpClient(); } catch (Exception) { return; }
                var stream = client.GetStream();
                new Thread(() =>
                {
                    var reader = new StreamReader(stream, new UTF8Encoding(false));
                    try { string line; while ((line = reader.ReadLine()) != null) inbox.Enqueue(new KeyValuePair<NetworkStream, string>(stream, line)); }
                    catch (Exception) { }
                }) { IsBackground = true }.Start();
            }
        }

        // runs on the editor's update, which keeps running while Play mode is paused
        void Pump()
        {
            if (pending != null)
            {
                if (!pending()) return;
                pending = null;
                var done = finish; finish = null; done();
                return;
            }
            if (busy || !inbox.TryDequeue(out var next)) return;
            Handle(next.Key, next.Value);
        }

        void Handle(NetworkStream stream, string line)
        {
            object id = null;
            void Reply(bool ok, object value)
            {
                var r = new Dictionary<string, object> { ["id"] = id, ["ok"] = ok };
                r[ok ? "result" : "error"] = value;
                var bytes = Encoding.UTF8.GetBytes(MiniJson.Serialize(r) + "\n");
                try { stream.Write(bytes, 0, bytes.Length); } catch (Exception) { }
                busy = false;
            }
            busy = true;
            try
            {
                var req = MiniJson.Parse(line) as Dictionary<string, object>;
                if (req == null || !(req.TryGetValue("cmd", out var c) && c is string)) { Reply(false, "a request is one JSON object with a cmd"); return; }
                req.TryGetValue("id", out id);
                Run((string)req["cmd"], req, v => Reply(true, v), e => Reply(false, e));
            }
            catch (Exception e) { Reply(false, e.Message); }
        }

        IPaprikaGame Game() => FindObjectsByType<MonoBehaviour>(FindObjectsSortMode.None).OfType<IPaprikaGame>().FirstOrDefault();

        static object ParseOr(string json, object fallback) { try { return MiniJson.Parse(json); } catch (Exception) { return fallback; } }

        void Step(int n, Action then)
        {
            int target = Time.frameCount + n;
#if UNITY_EDITOR
            int asked = -1;
#endif
            pending = () =>
            {
                if (Time.frameCount >= target) return true;
#if UNITY_EDITOR
                if (asked != Time.frameCount) { asked = Time.frameCount; EditorApplication.Step(); }
#endif
                return false;
            };
            finish = () => { frame += n; then(); };
        }

        void Run(string cmd, Dictionary<string, object> a, Action<object> ok, Action<string> fail)
        {
            var game = Game();
            switch (cmd)
            {
                case "hello":
                    ok(new Dictionary<string, object>
                    {
                        ["protocol"] = Protocol, ["engine"] = "unity", ["version"] = Application.unityVersion,
                        ["project"] = Path.GetDirectoryName(Application.dataPath), ["frame"] = frame, ["game"] = game != null,
                        ["describe"] = game != null ? ParseOr(game.Describe(), new Dictionary<string, object>()) : new Dictionary<string, object>(),
                        ["size"] = new List<object> { Screen.width, Screen.height },
                        ["renderer"] = SystemInfo.graphicsDeviceType + " on " + SystemInfo.graphicsDeviceName
                    });
                    return;
                case "observe":
                    ok(new Dictionary<string, object> { ["frame"] = frame, ["state"] = game != null ? MiniJson.Parse(game.Observe()) : SceneState() });
                    return;
                case "plain":
                    if (game == null) { fail("no MonoBehaviour implements IPaprikaGame"); return; }
                    try { MiniJson.Parse(game.Observe()); ok(new List<object>()); }
                    catch (FormatException e) { ok(new List<object> { "Observe() is not JSON: " + e.Message }); }
                    return;
                case "set_state":
                    if (game == null) { fail("set_state needs a MonoBehaviour implementing IPaprikaGame"); return; }
                    game.SetState(MiniJson.Serialize(a.TryGetValue("state", out var st) ? st : new Dictionary<string, object>()));
                    ok(new Dictionary<string, object> { ["frame"] = frame });
                    return;
                case "act":
                    if (game == null) { fail("act needs a MonoBehaviour implementing IPaprikaGame"); return; }
                    game.Act(MiniJson.Serialize(a.TryGetValue("input", out var input) ? input : new Dictionary<string, object>()));
                    ok(new Dictionary<string, object> { ["frame"] = frame });
                    return;
                case "key":
                {
                    string name = a.TryGetValue("name", out var nm) ? nm as string : null;
                    bool down = !a.TryGetValue("down", out var d) || d is bool b && b;
#if PAPRIKA_INPUT_SYSTEM
                    if (!Enum.TryParse<Key>(name, out _)) { fail("no Input System key named \"" + name + "\""); return; }
                    if (down) held.Add(name); else held.Remove(name);
                    var kb = Keyboard.current ?? InputSystem.AddDevice<Keyboard>();
                    InputSystem.QueueStateEvent(kb, new KeyboardState(held.Select(k => (Key)Enum.Parse(typeof(Key), k)).ToArray()));
                    ok(new Dictionary<string, object> { ["frame"] = frame });
#else
                    if (game == null) { fail("key steps need the Input System package, or an IPaprikaGame whose Act() takes { key, down }"); return; }
                    game.Act(MiniJson.Serialize(new Dictionary<string, object> { ["key"] = name, ["down"] = down }));
                    ok(new Dictionary<string, object> { ["frame"] = frame });
#endif
                    return;
                }
                case "step":
                {
                    int n = a.TryGetValue("frames", out var f) ? Convert.ToInt32(f) : 1;
                    if (n < 1) { ok(new Dictionary<string, object> { ["frame"] = frame }); return; }
                    Step(n, () => ok(new Dictionary<string, object> { ["frame"] = frame }));
                    return;
                }
                case "capture":
                {
                    var cam = Camera.main;
                    if (cam == null) { fail("no camera tagged MainCamera to capture"); return; }
                    int w = Screen.width, h = Screen.height;
                    var rt = RenderTexture.GetTemporary(w, h, 24);
                    var was = cam.targetTexture;
                    cam.targetTexture = rt; cam.Render(); cam.targetTexture = was;
                    var prev = RenderTexture.active; RenderTexture.active = rt;
                    var tex = new Texture2D(w, h, TextureFormat.RGB24, false);
                    tex.ReadPixels(new Rect(0, 0, w, h), 0, 0); tex.Apply();
                    RenderTexture.active = prev; RenderTexture.ReleaseTemporary(rt);
                    var png = Convert.ToBase64String(tex.EncodeToPNG());
                    Destroy(tex);
                    ok(new Dictionary<string, object> { ["frame"] = frame, ["width"] = w, ["height"] = h, ["png"] = png });
                    return;
                }
                case "scene":
                    ok(SceneList());
                    return;
                case "reload":
                {
                    foreach (var k in held.ToList()) Run("key", new Dictionary<string, object> { ["name"] = k, ["down"] = false }, _ => { }, _ => { });
                    held.Clear();
                    var scene = SceneManager.GetActiveScene();
#if UNITY_EDITOR
                    EditorSceneManager.LoadSceneInPlayMode(scene.path, new LoadSceneParameters(LoadSceneMode.Single));
#else
                    SceneManager.LoadScene(scene.buildIndex);
#endif
                    UnityEngine.Random.InitState(seed);
                    Step(1, () => { frame = 0; UnityEngine.Random.InitState(seed); ok(new Dictionary<string, object> { ["frame"] = 0 }); });
                    return;
                }
                case "eval":
                    fail("Unity has no expression evaluator in the bridge: read state through IPaprikaGame.Observe(), or use Unity's CLI or MCP for editor commands");
                    return;
                case "stats":
                    ok(Stats());
                    return;
                case "perf":
                {
                    int n = Math.Max(1, Math.Min(3600, a.TryGetValue("frames", out var f) ? Convert.ToInt32(f) : 120));
                    var t0 = DateTime.UtcNow;
                    Step(n, () =>
                    {
                        var s = Stats();
                        s["frames"] = n;
                        s["wall_ms_per_frame"] = (DateTime.UtcNow - t0).TotalMilliseconds / n;
                        ok(s);
                    });
                    return;
                }
                case "logs":
                    lock (logLock)
                    {
                        ok(new Dictionary<string, object> { ["errors"] = errors.Cast<object>().ToList(), ["lines"] = lines.Cast<object>().ToList() });
                        errors.Clear(); lines.Clear();
                    }
                    return;
                case "quit":
                    ok(new Dictionary<string, object>());
#if UNITY_EDITOR
                    EditorApplication.delayCall += () => EditorApplication.Exit(0);
#else
                    Application.Quit();
#endif
                    return;
            }
            fail("unknown cmd \"" + cmd + "\"");
        }

        Dictionary<string, object> Stats()
        {
            var s = new Dictionary<string, object> { ["frame"] = frame };
            s["objects"] = UnityEngine.Object.FindObjectsByType<Renderer>(FindObjectsSortMode.None).Count(r => r.isVisible);
#if UNITY_EDITOR
            s["draw_calls"] = UnityStats.drawCalls;
            s["primitives"] = UnityStats.triangles;
            s["process_ms"] = UnityStats.frameTime * 1000.0;
#endif
            return s;
        }

        // observe() for a game with no IPaprikaGame: each active root object's position, up to 64
        static Dictionary<string, object> SceneState()
        {
            var o = new Dictionary<string, object>();
            foreach (var go in SceneManager.GetActiveScene().GetRootGameObjects().Take(64))
            {
                var p = go.transform.position;
                o[go.name] = new Dictionary<string, object> { ["x"] = Math.Round(p.x, 3), ["y"] = Math.Round(p.y, 3), ["z"] = Math.Round(p.z, 3), ["visible"] = go.activeInHierarchy };
            }
            return o;
        }

        static Dictionary<string, object> SceneList()
        {
            var cam = Camera.main;
            var items = new List<object>();
            foreach (var r in FindObjectsByType<Renderer>(FindObjectsSortMode.None).Take(200))
            {
                string where = "";
                var p = r.bounds.center;
                if (!r.enabled || !r.gameObject.activeInHierarchy) where = "hidden";
                else if (cam == null) where = "no camera";
                else
                {
                    var v = cam.WorldToViewportPoint(p);
                    if (v.z < 0) where = "behind the camera";
                    else if (v.x < 0 || v.x > 1 || v.y < 0 || v.y > 1) where = "outside the view";
                }
                items.Add(new Dictionary<string, object> { ["name"] = r.gameObject.name, ["type"] = r.GetType().Name, ["where"] = where, ["size"] = Math.Round(r.bounds.size.magnitude, 3) });
            }
            return new Dictionary<string, object> { ["items"] = items, ["camera"] = cam == null ? "none" : cam.orthographic ? "orthographic" : "perspective" };
        }
    }
}

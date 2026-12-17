// Started by paprika3d (-paprikaPort on the command line): enter Play mode once the editor has loaded, so the bridge
// (Runtime/PaprikaBridge.cs) starts listening.
using System;
using UnityEditor;

namespace Paprika3D
{
    [InitializeOnLoad]
    static class PaprikaPlay
    {
        static PaprikaPlay()
        {
            if (Array.IndexOf(Environment.GetCommandLineArgs(), "-paprikaPort") < 0) return;
            if (EditorApplication.isPlayingOrWillChangePlaymode) return;
            EditorApplication.delayCall += () => EditorApplication.EnterPlaymode();
        }
    }
}

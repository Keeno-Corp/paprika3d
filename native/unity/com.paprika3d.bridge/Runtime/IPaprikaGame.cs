namespace Paprika3D
{
    /// <summary>The game contract paprika3d reads and sets, as window.__game is on a web page. Each string is JSON:
    /// Describe() its name, controls and units; Observe() its state; Act() one input ({ key, down } or { action, ... });
    /// SetState() any of Observe()'s keys at once. Put it on one MonoBehaviour in the scene.</summary>
    public interface IPaprikaGame
    {
        string Describe();
        string Observe();
        void Act(string inputJson);
        void SetState(string partialJson);
    }
}

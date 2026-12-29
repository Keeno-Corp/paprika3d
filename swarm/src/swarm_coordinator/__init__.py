"""Open-source BYOA Swarm Coordinator."""

from swarm_coordinator.board import (
    AgentSnapshot,
    BoardEvent,
    ConflictAssessment,
    DeterministicBoard,
    ShadowNeuralBoard,
)
from swarm_coordinator.middleware import CoordinatedInventoryWorkspace, CoordinatorMiddleware
_LAZY_EXPORTS = {
    "SidecarClient": ("swarm_coordinator.sidecar", "SidecarClient"),
    "SidecarService": ("swarm_coordinator.sidecar", "SidecarService"),
    "SwarmSidecarServer": ("swarm_coordinator.sidecar", "SwarmSidecarServer"),
    "B0WorkerContext": ("swarm_coordinator.smat_worker_runner", "B0WorkerContext"),
    "B0WorkerExecutionResult": ("swarm_coordinator.smat_worker_runner", "B0WorkerExecutionResult"),
    "B0WorkerTask": ("swarm_coordinator.smat_worker_runner", "B0WorkerTask"),
    "SMATWorkerDispatcher": ("swarm_coordinator.smat_worker_runner", "SMATWorkerDispatcher"),
    "evaluate_gate3_ab": ("swarm_coordinator.smat_worker_runner", "evaluate_gate3_ab"),
    "run_b0_minimal_swarm": ("swarm_coordinator.smat_worker_runner", "run_b0_minimal_swarm"),
}


def __getattr__(name: str):
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = __import__(mod_name, fromlist=[attr_name])
    value = getattr(mod, attr_name)
    globals()[name] = value
    return value

__all__ = [
    "AgentSnapshot",
    "B0WorkerContext",
    "B0WorkerExecutionResult",
    "B0WorkerTask",
    "BoardEvent",
    "ConflictAssessment",
    "CoordinatedInventoryWorkspace",
    "CoordinatorMiddleware",
    "DeterministicBoard",
    "SMATWorkerDispatcher",
    "ShadowNeuralBoard",
    "SidecarClient",
    "SidecarService",
    "SwarmSidecarServer",
    "evaluate_gate3_ab",
    "run_b0_minimal_swarm",
]

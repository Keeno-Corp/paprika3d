# Runs at editor start (Python plugin): start the paprika3d bridge when paprika3d launched the editor (-paprikaPort=N)
# or PAPRIKA3D_BRIDGE_PORT is set.
import paprika3d_bridge

paprika3d_bridge.start_if_asked()

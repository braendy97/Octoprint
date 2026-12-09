"""Independent leveling core. No printer connection at import."""

__version__ = "0.1.0"

__plugin_name__ = "Leveling"
__plugin_version__ = "0.2.1"
__plugin_pythoncompat__ = ">=3.11,<4"
__plugin_description__ = "Four-point and mesh leveling"
__plugin_implementation__ = None
__plugin_hooks__ = {}


def __plugin_load__():
    from .octoprint_entry import LevelingPlugin

    global __plugin_implementation__
    __plugin_implementation__ = LevelingPlugin()

    from .probe_bridge import ProbeBridge

    global __plugin_hooks__
    __plugin_hooks__ = ProbeBridge().hooks()

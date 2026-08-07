"""杀戮尖塔2 游戏策略引擎。"""

from .utf8_io import configure_utf8_stdio, dumps_json

configure_utf8_stdio()

__version__ = "0.1.0"
__all__ = ["__version__", "configure_utf8_stdio", "dumps_json"]

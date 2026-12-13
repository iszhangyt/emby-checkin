"""
兼容启动入口（支持直接 `python main.py`）

推荐以可编辑模式安装本项目后使用 `python -m autosignin` 或 `autosignin` 命令。
"""
import importlib
import sys
from pathlib import Path


def _bootstrap() -> None:
    try:
        module = importlib.import_module("autosignin.cli")
    except ModuleNotFoundError:
        src_path = str(Path(__file__).resolve().parent / "src")
        if src_path not in sys.path:
            sys.path.insert(0, src_path)
        module = importlib.import_module("autosignin.cli")
    module.main()


if __name__ == "__main__":
    _bootstrap()

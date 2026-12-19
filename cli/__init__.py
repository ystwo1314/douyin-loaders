# cli package — entry point is cli.main:main (see pyproject.toml).
# Do NOT import main here: doing so would shadow the cli.main submodule
# and break ``import cli.main as m`` in tests.

from __future__ import annotations


def _resolve_version() -> str:
    """解析 CLI 版本号。

    唯一真源是仓库根的 ``__init__.py``（``pyproject.toml`` 也通过
    ``tool.setuptools.dynamic`` 从同一个属性取值）。以普通 wheel 安装时仓库根
    模块不随包分发，此时回退到分发元数据；两者都拿不到才返回 ``unknown``，
    任何时候都不写死具体版本号。
    """
    try:
        from __init__ import __version__ as root_version

        return str(root_version)
    except ImportError:
        pass

    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as dist_version

    for dist_name in ("douyin-downloader", "douyin-loaders"):
        try:
            return str(dist_version(dist_name))
        except PackageNotFoundError:
            continue
    return "unknown"


__version__ = _resolve_version()

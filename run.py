#!/usr/bin/env python3
import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # PyInstaller 单文件模式：代码/资源在 _MEIPASS，配置与下载目录跟随 exe 所在目录。
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    project_root = Path(sys.executable).parent
    # 中文 Windows 控制台默认 GBK，rich 的 ⚠/emoji 在输出重定向时会编码失败。
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
else:
    bundle_root = Path(__file__).parent
    project_root = bundle_root

sys.path.insert(0, str(bundle_root))
os.chdir(project_root)

if __name__ == "__main__":
    from cli.main import main

    # 双击 exe 时没有命令行参数：结束后停住窗口，避免控制台一闪而过。
    double_click = getattr(sys, "frozen", False) and len(sys.argv) == 1

    if double_click and not (project_root / "config.yml").exists():
        print("未找到 config.yml。")
        print(
            "请把 config.example.yml 复制为 config.yml，填写 link 后重新双击运行；"
            "也可以在本目录打开命令行，使用 --help 查看参数。"
        )
        try:
            input("按 Enter 键退出...")
        except EOFError:
            pass
        sys.exit(1)

    main()

    if double_click:
        try:
            input("按 Enter 键退出...")
        except EOFError:
            pass

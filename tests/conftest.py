# -*- coding: utf-8 -*-
"""pytest 会话引导。

旧用例在模块导入期由 db.DB_PATH 绑定 DYEFAST_DATA（默认 /data）；
当评测/本地沙箱未注入 DYEFAST_DATA 且 /data 不可写时，给整个测试会话
兜底一个可写临时目录。已显式设置 DYEFAST_DATA（如容器 /data）时不覆盖。
f08 三个新文件各自用 monkeypatch 把 db 全局指到 tmp_path，互不干扰。
"""
import os
import tempfile

if not os.environ.get("DYEFAST_DATA"):
    os.environ["DYEFAST_DATA"] = tempfile.mkdtemp(prefix="dyefast-pytest-")

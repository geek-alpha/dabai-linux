# -*- coding: utf-8 -*-
"""shell 写文件识别 + 跨智能体文件写锁。"""
import asyncio

from harness import file_lock, shell_write


def test_shell_redirection():
    assert shell_write.targets("echo hi > out.txt") == ["out.txt"]
    assert shell_write.targets("cat a >> b.log") == ["b.log"]
    assert shell_write.targets("cmd 2> err.log") == ["err.log"]
    # 引号里的 > 不是重定向；fd 重定向与空设备不算写文件
    assert shell_write.targets('echo "a > b" > c.txt') == ["c.txt"]
    assert shell_write.targets("python x.py > /dev/null 2>&1") == []
    assert shell_write.targets("python x.py 2>&1") == []


def test_shell_tee_and_sed():
    assert shell_write.targets("echo hi | tee log.txt") == ["log.txt"]
    assert shell_write.targets("echo hi | tee -a log.txt") == ["log.txt"]
    assert shell_write.targets("sed -i 's/a/b/' src/a.py") == ["src/a.py"]


def test_shell_powershell_write():
    assert shell_write.targets("Set-Content -Path .\\a.py -Value 1") == ["a.py"]
    assert shell_write.targets("'x' | Out-File -FilePath out.log") == ["out.log"]


def test_shell_non_write_commands():
    assert shell_write.targets("pytest -q") == []
    assert shell_write.targets("python tools/status.py") == []
    assert shell_write.is_shell_tool("shell_run") is True
    assert shell_write.is_shell_tool("code_edit") is False


def test_agent_counts_shell_write_as_edit():
    from agent import _is_edit_call
    assert _is_edit_call("shell_run", {"command": "echo x > a.py"}) is True
    assert _is_edit_call("shell_run", {"command": "pytest -q"}) is False


def test_shell_and_code_edit_share_lock_key(tmp_path):
    args_shell = {"command": "echo x > a.py", "cwd": str(tmp_path)}
    args_edit = {"path": "a.py", "root": str(tmp_path)}
    assert file_lock.keys_for("shell_run", args_shell) == \
        file_lock.keys_for("code_edit", args_edit)


def test_write_lock_serializes_same_file(tmp_path):
    f = str(tmp_path / "a.py")
    seq = []

    async def worker(tag):
        async with file_lock.write_lock("code_edit", {"path": f},
                                        owner=tag, wait_timeout=2):
            seq.append(("enter", tag))
            await asyncio.sleep(0.05)
            seq.append(("exit", tag))

    async def main():
        await asyncio.wait_for(asyncio.gather(worker("a"), worker("b")), timeout=5)

    asyncio.run(main())
    # 同一文件必须严格串行：第一个进入的必须先退出，另一个才能进入
    assert [x[0] for x in seq] == ["enter", "exit", "enter", "exit"]
    assert seq[0][1] == seq[1][1]


def test_write_lock_busy_times_out(tmp_path):
    f = str(tmp_path / "a.py")
    started = None
    release = None

    async def main():
        nonlocal started, release
        started = asyncio.Event()
        release = asyncio.Event()

        async def holder():
            async with file_lock.write_lock("code_edit", {"path": f}, wait_timeout=1):
                started.set()
                await release.wait()

        async def contender():
            await started.wait()
            try:
                async with file_lock.write_lock("code_edit", {"path": f}, wait_timeout=0.05):
                    return "acquired"
            except file_lock.LockBusy:
                return "busy"

        task = asyncio.create_task(holder())
        got = await contender()
        release.set()
        await task
        return got

    assert asyncio.run(main()) == "busy"


def test_readonly_tool_has_no_lock():
    assert file_lock.keys_for("code_read", {"path": "a.py"}) == []
    assert file_lock.needs_lock("code_read", {"path": "a.py"}) is False


def test_multi_file_edit_locks_each_path(tmp_path):
    keys = file_lock.keys_for("code_edit", {
        "files": "a.py,b.py", "root": str(tmp_path)})
    one = file_lock.keys_for("code_edit", {"path": "b.py", "root": str(tmp_path)})
    assert len(keys) == 2
    assert one[0] in keys


def test_media_tool_is_not_globally_serialized():
    """媒体/下载类工具不该因为「判不出资源键」被全局锁串行。"""
    assert file_lock.keys_for("anim_download", {"url": "x"}) == []
    assert file_lock.keys_for("shell_run", {"command": "python train.py"}) == []

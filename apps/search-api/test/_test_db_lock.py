"""测试库会话独占锁（BSD flock）：integration/e2e 的 sessionstart 在重建库之前必须先获取。

背景（2026-12-06 实证）：integration 与 e2e 并发时，两个 conftest 各自重建 .env.test
指向的同一共享测试库（e2e 侧 DROP ... WITH (FORCE) 会终止对方全部连接），对方会话
FK 炸（threads_user_id_fkey / turn_events_turn_id_fkey）、建轮 500——「并发互污」。
本模块以内核级 flock 把「并发互污」降级为「排队串行」：后到会话阻塞等待并打印提示，
锁持有至 pytest 进程退出（模块级 fd 保引用 + 内核在进程退出时自动释放——崩溃残留
不阻塞后来者，sessionfinish 无需显式释放）。

形态说明：独立小模块而非公共 conftest 函数——pytest 的 conftest 不走普通 import，
子目录 conftest 无法 `from conftest import ...`；普通模块才能被两个 conftest 以仓库
既有习惯导入（`from test.xxx import ...`，同 test.integration.stub_flow /
test.unit.turn_fakes 先例）。unit 层不碰库，不加锁（零改动）。
"""
import fcntl
import os

_TEST_DB_LOCK_PATH = "/tmp/ai_search_test_db.lock"
#: 模块级保引用：fd 被关闭/GC 即释放锁——必须存活到进程退出，锁才覆盖整个测试期
_TEST_DB_LOCK_FD: int | None = None


def acquire_test_db_lock() -> None:
    """测试库会话独占锁（flock）：integration/e2e 的 sessionstart 必须先获取。

    内核级 BSD flock——持有进程退出即自动释放（崩溃残留不阻塞后来者）。
    后到会话阻塞等待并打印提示，把「并发互污」降级为「排队串行」。
    锁持有至 pytest 进程退出（模块级 fd 保引用），覆盖整个测试期。
    """
    global _TEST_DB_LOCK_FD
    fd = os.open(_TEST_DB_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("[test-db-lock] 获取测试库独占锁", flush=True)
    except BlockingIOError:
        print("[test-db-lock] 其他 pytest 会话持有测试库锁（integration/e2e 不可并发），排队等待中…", flush=True)
        fcntl.flock(fd, fcntl.LOCK_EX)
        print("[test-db-lock] 前序会话已结束，获得测试库锁", flush=True)
    _TEST_DB_LOCK_FD = fd

"""Cross-platform single-writer lock for collection tasks."""
from contextlib import contextmanager
import sys

@contextmanager
def single_writer(data_dir):
    """OS lock releases on crash; retain the harmless lock file."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "collector.lock").open("a+b") as handle:#"a+b" :append and read/write in binary mode. If the file does not exist, it will be created. The file pointer is at the end of the file after opening.
        handle.seek(0)#文件的当前位置移动到开头。
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)#锁定文件，此时如果其他进程也尝试锁定这个文件，就会失败。
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield#出去执行代码采集数据
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)#解锁文件，允许其他进程锁定这个文件。

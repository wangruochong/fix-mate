"""本机上的 FixMate 服务:端口有没有被占用、服务有没有在响应。"""

import fcntl
import os
import socket
import urllib.request
from pathlib import Path

LOCK_NAME = "fixmate.lock"


def port_in_use(host: str, port: int) -> bool:
    """端口上是不是已经有程序在监听。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((host, port)) == 0


def responding(host: str, port: int) -> bool:
    """FixMate 的服务是不是在响应(请求 /api/setup,3 秒超时)。"""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/setup", timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


class InstanceRunning(Exception):
    """这个数据目录已经有一个 FixMate 在用了。消息里是对方记下的信息(进程号、端口)。"""


def acquire_instance_lock(data_dir: Path, port: int):
    """同一个数据目录同时只能有一个 FixMate 在用。

    否则两个会各自轮询飞书、重复处理缺陷、重复评论和打包,还会同时写同一个数据库。

    用文件锁(flock):进程退出、崩溃、被杀,系统都会自动放掉锁,不会留下「假的占用」。
    返回打开的锁文件,**调用方要一直拿着它**(进程运行期间不能被回收),退出时自然释放。
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    handle = (data_dir / LOCK_NAME).open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.seek(0)
        info = handle.read().strip()
        handle.close()
        raise InstanceRunning(info) from None
    handle.seek(0)
    handle.truncate()
    handle.write(f"进程 {os.getpid()},端口 {port}")
    handle.flush()
    return handle

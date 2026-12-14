"""本机上的 FixMate 服务:端口有没有被占用、服务有没有在响应。"""

import socket
import urllib.request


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

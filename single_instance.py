"""
同じ記録プログラムを二重に起動しないための仕組み。
二重に動くと、同じ内容が2回記録される。
"""
import socket


def acquire(port: int) -> socket.socket | None:
    """このPC内のポートを1つ確保する。すでに使われていれば None。

    返り値は、プログラムが終わるまで保持すること。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.close()
        return None
    return sock

"""Host 入口：python -m host

环境变量 TINYCODER_HOST_TOKEN 必须由 Electron 主进程传入；绑定 127.0.0.1 的
操作系统分配端口，并在 stdout 打印一行 ready JSON。父进程 stdin 关闭时退出。
"""

import json
import os
import socket
import sys
import threading


def main() -> int:
    token = os.environ.get("TINYCODER_HOST_TOKEN", "").strip()
    if not token:
        print("TINYCODER_HOST_TOKEN is required", file=sys.stderr)
        return 2

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]

    from host.server import create_app

    app = create_app(token=token)
    import uvicorn

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        log_level="warning",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)

    def watch_parent() -> None:
        """stdin 管道关闭（父进程退出）时优雅关闭。"""
        try:
            stream = getattr(sys.stdin, "buffer", sys.stdin)
            if stream is None:
                return
            while stream.read(4096):
                pass
        except Exception:
            pass
        server.should_exit = True

    threading.Thread(target=watch_parent, daemon=True).start()

    print(json.dumps({"event": "ready", "port": port}), flush=True)
    try:
        server.run(sockets=[sock])
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

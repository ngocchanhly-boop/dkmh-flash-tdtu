#!/usr/bin/env python3
"""Entry point for DKMH Flash TDTU web application (local & Render.com cloud ready)."""

import argparse
import os
import sys

from backend.api import create_server


def main() -> None:
    env_port = os.environ.get("PORT")
    default_host = "0.0.0.0" if (env_port or os.environ.get("RENDER")) else "127.0.0.1"
    default_port = int(env_port) if env_port and env_port.isdigit() else 8000

    parser = argparse.ArgumentParser(description="DKMH Flash TDTU — Tự động đăng ký môn học Đại học Tôn Đức Thắng")
    parser.add_argument("--host", default=default_host, help="Địa chỉ bind (mặc định: 127.0.0.1 local, 0.0.0.0 trên Render)")
    parser.add_argument("--port", type=int, default=default_port, help="Cổng lắng nghe (mặc định: $PORT hoặc 8000)")
    args = parser.parse_args()

    if args.port in (45157, 45158):
        print("Cổng 45157 và 45158 được dành riêng cho hệ thống. Vui lòng dùng cổng khác (vd: 8000).", file=sys.stderr)
        sys.exit(1)

    server = create_server(host=args.host, port=args.port)
    print(f"DKMH Flash TDTU đang chạy tại http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐang dừng DKMH Flash TDTU...", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

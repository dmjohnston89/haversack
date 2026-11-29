"""Container healthcheck: exit 0 if /api/health answers 200 on the tunnel port or the LAN port."""

import sys
import urllib.request

PORTS = (8080, 8081)


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(0 if any(healthy(p) for p in PORTS) else 1)

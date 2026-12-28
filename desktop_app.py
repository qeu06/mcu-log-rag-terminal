from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn

from app.main import create_app


def _runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _ensure_stdio_for_windowed_mode(project_root: Path) -> None:
    """Redirect None stdio streams when launched without a console (pythonw / frozen exe)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    logs_dir = project_root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_fp = (logs_dir / "desktop_runtime.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_fp
    if sys.stderr is None:
        sys.stderr = log_fp


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until_ready(url: str, timeout_sec: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.08)
    raise RuntimeError(f"Local backend did not become ready in {timeout_sec}s")


def _run_smoke_test(base_url: str, out_file: Path | None) -> None:
    """Exercise frozen backend endpoints and pywebview import without opening a GUI window."""
    import webview  # noqa: F401
    import pymupdf  # noqa: F401

    checks: dict[str, object] = {}
    with urllib.request.urlopen(f"{base_url}/api/health", timeout=3.0) as r:
        checks["health"] = json.loads(r.read().decode("utf-8"))
    with urllib.request.urlopen(f"{base_url}/", timeout=3.0) as r:
        checks["index_status"] = r.status
    with urllib.request.urlopen(f"{base_url}/api/chips", timeout=3.0) as r:
        checks["chips"] = [c["chip_id"] for c in json.loads(r.read().decode("utf-8"))]
    with urllib.request.urlopen(f"{base_url}/api/chips/stm32f103", timeout=3.0) as r:
        checks["stm32f103_openocd_target"] = json.loads(r.read().decode("utf-8")).get("debug", {}).get("openocd_target")
    with urllib.request.urlopen(f"{base_url}/api/chips/stm32f103/peripherals/inspectable", timeout=3.0) as r:
        checks["stm32f103_svd_peripherals"] = len(json.loads(r.read().decode("utf-8")))
    with urllib.request.urlopen(f"{base_url}/api/debug/config", timeout=3.0) as r:
        dbg = json.loads(r.read().decode("utf-8"))
        checks["addr2line_detected"] = bool(dbg.get("addr2line_resolved"))
        checks["openocd_detected"] = bool(dbg.get("openocd_resolved"))
    with urllib.request.urlopen(f"{base_url}/api/rag/manuals", timeout=3.0) as r:
        checks["manuals_count"] = len(json.loads(r.read().decode("utf-8")))

    payload = json.dumps(
        {
            "chip_id": "stm32f103",
            "raw_log": "HardFault_Handler\nSCB->HFSR=0x40000000\nSCB->CFSR=0x00008200\nSCB->BFAR=0x40021000",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/faults/analyze",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=3.0) as r:
        analyzed = json.loads(r.read().decode("utf-8"))
        checks["fault_kind"] = analyzed["fault_kind"]
        checks["peripheral"] = analyzed["peripheral_hits"][0]["region_name"]

    result_text = "SMOKE_TEST_PASSED " + json.dumps(checks, ensure_ascii=False)
    if out_file is not None:
        out_file.write_text(result_text, encoding="utf-8")
    print(result_text, flush=True)


def main() -> None:
    """Launch the FastAPI terminal inside a native Windows WebView2 desktop window."""
    project_root = _runtime_root()
    _ensure_stdio_for_windowed_mode(project_root)

    smoke_mode = "--smoke-test" in sys.argv
    smoke_out: Path | None = None
    if smoke_mode:
        idx = sys.argv.index("--smoke-test")
        if idx + 1 < len(sys.argv) and not sys.argv[idx + 1].startswith("-"):
            smoke_out = Path(sys.argv[idx + 1])

    port = _find_free_port()
    app = create_app()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        loop="asyncio",
        http="h11",
        ws="websockets",
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, name="LocalBackend", daemon=True)
    server_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    _wait_until_ready(f"{base_url}/api/health")

    try:
        if smoke_mode:
            _run_smoke_test(base_url, smoke_out)
            return

        try:
            import webview
        except ImportError as exc:
            raise SystemExit("pywebview is not installed. Run: pip install pywebview") from exc

        webview.create_window(
            title="MCU Diagnostic Terminal",
            url=base_url,
            width=1440,
            height=900,
            min_size=(1060, 700),
        )
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        icon_file = bundle_root / "app" / "static" / "app_icon.ico"
        webview.start(icon=str(icon_file) if icon_file.is_file() else None)
    finally:
        server.should_exit = True
        server_thread.join(timeout=3.0)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Launch the localhost-only FastAPI + WebSocket Defense Monitoring Dashboard.

Strictly binds to ``127.0.0.1`` (never 0.0.0.0) and exposes ZERO order-execution routes.

Usage:
    # Offline Demo / Replay mode (safe during defense even without internet):
    python3 scripts/run_dashboard.py --mode demo --db data/study_fresh_20261128.duckdb --port 8050

    # Live read-only mode (runs its own lightweight read-only API clients, never opens collector DB):
    python3 scripts/run_dashboard.py --mode live --prod --port 8050
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
import uvicorn

from dashboard.app import DashboardController, create_app


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Localhost-only Kalshi-Polymarket research monitoring dashboard.")
    parser.add_argument("--mode", choices=["live", "demo"], default="demo", help="Feed mode (live or offline demo)")
    parser.add_argument(
        "--db",
        type=str,
        default="data/study_fresh_20261128.duckdb",
        help="DuckDB snapshot file for demo/replay mode (opened strictly read-only)",
    )
    parser.add_argument("--port", type=int, default=8050, help="Localhost port (default: 8050)")
    parser.add_argument("--sandbox", action="store_true", default=False, help="Use Kalshi sandbox in live mode")
    parser.add_argument("--prod", action="store_true", default=False, help="Use Kalshi production (read-only) in live mode")
    parser.add_argument("--interval", type=float, default=5.0, help="Live polling interval in seconds")
    return parser


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = build_arg_parser().parse_args()

    is_sandbox = True if args.sandbox and not args.prod else False
    controller = DashboardController(
        mode=args.mode,
        demo_db_path=args.db if args.mode == "demo" else None,
        kalshi_is_sandbox=is_sandbox,
        poll_interval_s=args.interval,
    )
    app = create_app(controller=controller, start_loop=True)

    # Hard-bind strictly to 127.0.0.1 (localhost only)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")


if __name__ == "__main__":
    main()


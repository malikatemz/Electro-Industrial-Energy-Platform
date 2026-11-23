import subprocess
import sys

MAX_ITERATIONS = 5


def run_tests():
    result = subprocess.run(["pytest"], capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def run_app_check():
    result = subprocess.run(
        ["python", "app/main.py"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.returncode, result.stdout + result.stderr


def main():
    for i in range(MAX_ITERATIONS):
        print(f"\n--- ITERATION {i+1} ---")

        code, output = run_tests()

        if code == 0:
            print("✅ Tests passed")
            break
        else:
            print("❌ Tests failed")
            print(output)

            # Send to Codex/Claude
            print("\n➡️ ACTION REQUIRED:")
            print("Fix the failing tests and errors above.")

    print("\nLoop finished.")
"""Development loop CLI for the Electro-Industrial Energy Platform.

Runs the full test suite, performs a quick API smoke test, and runs
anomaly detection over synthetic data — all in one command.

Usage:
    python dev_loop.py           # full run
    python dev_loop.py --tests   # tests only
    python dev_loop.py --smoke   # API smoke test only
    python dev_loop.py --anomaly # anomaly check only
    python dev_loop.py --pipeline # pipeline smoke only
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import textwrap
from datetime import timezone

import numpy as np
import pandas as pd

MAX_ITERATIONS = 5

GREEN  = "\033[92m"
RED    = "\033[91m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

def _ok(msg):   print(f"{GREEN}✅  {msg}{RESET}")
def _fail(msg): print(f"{RED}❌  {msg}{RESET}")
def _info(msg): print(f"{CYAN}ℹ️   {msg}{RESET}")
def _warn(msg): print(f"{YELLOW}⚠️   {msg}{RESET}")
def _head(msg): print(f"\n{BOLD}{msg}{RESET}\n{'─' * len(msg)}")


def run_tests(max_iterations=MAX_ITERATIONS):
    _head("TEST SUITE")
    for i in range(max_iterations):
        _info(f"Iteration {i + 1}/{max_iterations}")
        result = subprocess.run([sys.executable, "-m", "pytest", "-v", "--tb=short"])
        if result.returncode == 0:
            _ok("All tests passed")
            return True
        _fail(f"Tests failed (iteration {i + 1})")
        if i < max_iterations - 1:
            _warn("Retrying…")
    _fail("Tests still failing after all iterations")
    return False


def run_smoke_test():
    _head("API SMOKE TEST")
    try:
        from datetime import datetime, timedelta
        from fastapi.testclient import TestClient
        from app.api.main import app

        client = TestClient(app)

        r = client.get("/health")
        assert r.status_code == 200
        _ok("/health → 200 OK")

        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        timestamps = [(now - timedelta(hours=i)).isoformat() for i in range(120, 0, -1)]
        r = client.post("/forecast", json={
            "timestamps": timestamps,
            "load_kw": [150 + (i % 10) * 5 for i in range(120)],
            "horizon": 6,
        })
        assert r.status_code == 200 and len(r.json()) == 6
        _ok("/forecast → 200 OK (6 points)")

        r = client.post("/optimize", json={
            "demand_kw": [100.0] * 12,
            "prices_per_kwh": [0.1] * 12,
            "battery_capacity_kwh": 100,
            "max_charge_kw": 25,
            "max_discharge_kw": 25,
            "initial_soc_kwh": 50,
            "charge_efficiency": 0.95,
            "discharge_efficiency": 0.95,
        })
        assert r.status_code == 200 and "total_cost" in r.json()
        _ok(f"/optimize → 200 OK (cost={r.json()['total_cost']:.4f})")
        return True
    except Exception as exc:
        _fail(f"Smoke test failed: {exc}")
        return False


def run_anomaly_check():
    _head("ANOMALY DETECTION CHECK")
    try:
        from app.services.anomaly import AnomalyDetector

        rng = np.random.default_rng(99)
        hours = 168
        idx = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("h"), periods=hours, freq="h")
        t = np.arange(hours)
        load = 200 + 40 * np.sin(2 * np.pi * t / 24) + rng.normal(0, 6, hours)
        load[30] *= 2.4
        load[80:88] *= 1.35
        load[100] *= 0.2

        df = pd.DataFrame({"timestamp": idx, "load_kw": load})
        result = AnomalyDetector().detect(df)

        _info(f"Series: {result.series_length} hrs | Alerts: {result.total_anomalies} | Rate: {result.anomaly_rate_pct:.2f}%")
        for alert in result.alerts[:5]:
            sev_col = RED if alert.severity in ("critical", "high") else YELLOW
            print(f"  {sev_col}[{alert.severity.upper():8}]{RESET} {alert.message[:90]}")
        if result.total_anomalies > 5:
            _info(f"  … and {result.total_anomalies - 5} more")
        _ok(f"{result.total_anomalies} alert(s) generated")
        return True
    except Exception as exc:
        _fail(f"Anomaly check failed: {exc}")
        return False


def run_pipeline_smoke():
    _head("PIPELINE SMOKE")
    try:
        import tempfile
        from pathlib import Path
        from app.pipeline.train import DemandTrainingPipeline

        rng = np.random.default_rng(7)
        hours = 240
        idx = pd.date_range("2025-01-01", periods=hours, freq="h", tz="UTC")
        load = 200 + 30 * np.sin(np.arange(hours) * 2 * np.pi / 24) + rng.normal(0, 5, hours)
        df = pd.DataFrame({"timestamp": idx, "load_kw": load})

        with tempfile.TemporaryDirectory() as tmpdir:
            data_path = Path(tmpdir) / "smoke.csv"
            model_path = Path(tmpdir) / "model.joblib"
            df.to_csv(data_path, index=False)
            artifacts = DemandTrainingPipeline().train(data_path=data_path, model_path=model_path)

        _ok(f"MAE={artifacts.metrics['mae']:.2f}  RMSE={artifacts.metrics['rmse']:.2f}  MAPE={artifacts.metrics['mape']:.2f}%")
        _ok(f"CV-MAE={artifacts.cv_metrics['cv_mae']:.2f}  CV-RMSE={artifacts.cv_metrics['cv_rmse']:.2f}")
        return True
    except Exception as exc:
        _fail(f"Pipeline smoke failed: {exc}")
        return False


def _print_summary(results):
    _head("SUMMARY")
    for name, passed in results.items():
        (_ok if passed else _fail)(name)
    print()
    if all(results.values()):
        print(f"{BOLD}{GREEN}All checks passed ✅{RESET}")
    else:
        failed = [k for k, v in results.items() if not v]
        print(f"{BOLD}{RED}Failed: {', '.join(failed)}{RESET}")


def build_parser():
    p = argparse.ArgumentParser(
        description="Energy Platform dev loop",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""
            Examples:
              python dev_loop.py               run everything
              python dev_loop.py --tests       tests only
              python dev_loop.py --smoke       API smoke only
              python dev_loop.py --anomaly     anomaly check only
              python dev_loop.py --pipeline    pipeline smoke only
        """),
    )
    p.add_argument("--tests",    action="store_true")
    p.add_argument("--smoke",    action="store_true")
    p.add_argument("--anomaly",  action="store_true")
    p.add_argument("--pipeline", action="store_true")
    return p


def main():
    args = build_parser().parse_args()
    run_all = not any([args.tests, args.smoke, args.anomaly, args.pipeline])
    results = {}
    if run_all or args.tests:    results["Tests"]              = run_tests()
    if run_all or args.smoke:    results["API smoke"]          = run_smoke_test()
    if run_all or args.anomaly:  results["Anomaly detection"]  = run_anomaly_check()
    if run_all or args.pipeline: results["Pipeline smoke"]     = run_pipeline_smoke()
    _print_summary(results)
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()

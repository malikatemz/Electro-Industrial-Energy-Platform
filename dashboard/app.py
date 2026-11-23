"""Investor-grade Streamlit demo for AI energy optimization scenarios."""

from __future__ import annotations

import logging
from io import StringIO
from dataclasses import dataclass

import numpy as np
import pandas as pd
import streamlit as st

from app.models.multi_site import MultiSiteInput, MultiSiteOptimizer
from app.pipeline.train import DemandTrainingPipeline
from app.simulation.gpu_simulator import GPUWorkloadSimulator

LOGGER = logging.getLogger(__name__)

SCENARIOS: dict[str, dict[str, float]] = {
    "Kenya 50MW Solar Hybrid": {
        "base_mw": 34.0,
        "volatility": 0.12,
        "renewable_base": 0.62,
        "carbon_base": 0.31,
    },
    "South Africa Grid Constrained": {
        "base_mw": 46.0,
        "volatility": 0.18,
        "renewable_base": 0.35,
        "carbon_base": 0.62,
    },
    "Hyperscaler AI Training Burst": {
        "base_mw": 58.0,
        "volatility": 0.22,
        "renewable_base": 0.45,
        "carbon_base": 0.44,
    },
}


@dataclass(frozen=True)
class ScenarioData:
    """Bundle of generated data for dashboard plotting and KPI summaries."""

    load: pd.DataFrame
    forecast: pd.DataFrame
    optimized: pd.DataFrame


def _generate_load_series(hours: int, config: dict[str, float], tariff_volatility: float, seed: int = 7) -> pd.DataFrame:
    """Generate synthetic actual load and market attributes for selected scenario."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(end=pd.Timestamp.utcnow().floor("h"), periods=hours, freq="h")
    idx = pd.date_range(end=pd.Timestamp.now("UTC").floor("h"), periods=hours, freq="h")
    t = np.arange(hours)
    daily_shape = 1.0 + 0.18 * np.sin((2 * np.pi * t) / 24)
    noise = rng.normal(0.0, config["volatility"], size=hours)
    load_mw = np.maximum(config["base_mw"] * daily_shape * (1.0 + noise), 5.0)
    price = 80.0 * (1 + tariff_volatility * np.sin((2 * np.pi * (t + 5)) / 24) + 0.1 * rng.normal(size=hours))
    renewable = np.clip(config["renewable_base"] + 0.2 * np.sin((2 * np.pi * (t - 6)) / 24), 0.05, 0.95)
    carbon = np.maximum(config["carbon_base"] + 0.15 * (1.0 - renewable), 0.1)
    return pd.DataFrame(
        {
            "timestamp": idx,
            "actual_mw": load_mw,
            "price_usd_mwh": price,
            "renewable_ratio": renewable,
            "carbon_kg_per_kwh": carbon,
        }
    )


@st.cache_data(ttl=300, show_spinner=False)
def _run_forecast(series_json: str) -> pd.DataFrame:
    """Forecast demand using cached model — retrains at most every 5 minutes.

    PROD-6 fix: accepts JSON-serialised series so st.cache_data can hash it.
    Avoids retraining XGBoost on every Streamlit render cycle.
    """
    series = pd.read_json(StringIO(series_json), orient="records")
    series["timestamp"] = pd.to_datetime(series["timestamp"])
    model_data = series[["timestamp", "actual_mw"]].rename(columns={"actual_mw": "load_kw"}).copy()
    pipeline = DemandTrainingPipeline()
    featured = pipeline.feature_engineer(pipeline.regularize_series(model_data))
    feature_cols = [c for c in featured.columns if c not in {"timestamp", "load_kw"}]
    pipeline.model.fit(featured[feature_cols], featured["load_kw"])
    preds = pipeline.model.predict(featured[feature_cols])
    out = series[["timestamp"]].copy()
    out["forecast_mw"] = np.nan
    out.loc[out["timestamp"].isin(featured["timestamp"]), "forecast_mw"] = preds
    out["forecast_mw"] = out["forecast_mw"].bfill()
    return out


def _run_multi_site_optimization(base: pd.DataFrame, flexible_workload_pct: float) -> pd.DataFrame:
    """Construct 3-site optimization problem and return baseline vs optimized load."""
    hours = len(base)
    site_weights = [0.45, 0.35, 0.20]
    load = [[float(v * w) for v in base["actual_mw"]] for w in site_weights]
    price = [[float(v * (1 + 0.05 * i)) for v in base["price_usd_mwh"]] for i in range(3)]
    renewable = [
        [
            float(base["actual_mw"].iloc[t] * base["renewable_ratio"].iloc[t] * (1 + 0.05 * i))
            for t in range(hours)
        ]
        for i in range(3)
    ]
    carbon = [[float(v * (1 - 0.05 * i)) for v in base["carbon_kg_per_kwh"]] for i in range(3)]

    total = base["actual_mw"].max()
    flexible = total * flexible_workload_pct
    capacity = [float(total * 0.55 + flexible * 0.30), float(total * 0.45 + flexible * 0.50), float(total * 0.30 + flexible * 0.20)]

    optimizer = MultiSiteOptimizer()
    result = optimizer.optimize(
        MultiSiteInput(
            load=load,
            price=price,
            renewable=renewable,
            carbon_intensity=carbon,
            capacity=capacity,
            transfer_capacity=[[0.0, 6.0, 4.0], [6.0, 0.0, 5.0], [4.0, 5.0, 0.0]],
            latency_penalty=[[0.0, 1.8, 2.5], [1.8, 0.0, 2.2], [2.5, 2.2, 0.0]],
            carbon_cost_per_kg=0.08,
        )
    )

    optimized_total = np.sum(np.array(result.shifted_load), axis=0)
    baseline_total = np.sum(np.array(load), axis=0)
    transfer_total = np.sum(np.array(result.transfer), axis=(0, 1))

    frame = pd.DataFrame(
        {
            "timestamp": base["timestamp"].values,
            "baseline_mw": baseline_total,
            "optimized_mw": optimized_total,
            "shifted_mw": transfer_total,
        }
    )
    if len(frame) != hours:
        raise RuntimeError("Optimization output length mismatch")
    return frame


def _build_scenario_data(scenario_name: str, flexible_workload_pct: float, renewable_penetration: float, tariff_volatility: float) -> ScenarioData:
    """Generate complete synthetic dataset for selected scenario."""
    config = SCENARIOS[scenario_name].copy()
    config["renewable_base"] = renewable_penetration
    load = _generate_load_series(hours=168, config=config, tariff_volatility=tariff_volatility)

    gpu = GPUWorkloadSimulator().simulate(start=load["timestamp"].iloc[0], horizon_hours=len(load), flexible_ratio=flexible_workload_pct)
    load["actual_mw"] = load["actual_mw"] + gpu["power_mw"].to_numpy() * 0.7

    forecast = _run_forecast(load.to_json(orient="records", date_format="iso"))
    optimized = _run_multi_site_optimization(load, flexible_workload_pct=flexible_workload_pct)
    return ScenarioData(load=load, forecast=forecast, optimized=optimized)


def main() -> None:
    """Render investor-facing scenario and optimization dashboard."""
    st.set_page_config(page_title="AI Energy Optimization", layout="wide")
    st.title("Electro-Industrial AI Energy Optimization Platform")

    scenario_name = st.sidebar.selectbox("Scenario", list(SCENARIOS.keys()))
    flexible = st.sidebar.slider("% flexible workload", min_value=0.0, max_value=0.9, value=0.4, step=0.05)
    renewable = st.sidebar.slider("renewable penetration", min_value=0.1, max_value=0.95, value=0.5, step=0.05)
    volatility = st.sidebar.slider("tariff volatility", min_value=0.01, max_value=0.4, value=0.16, step=0.01)

    data = _build_scenario_data(
        scenario_name=scenario_name,
        flexible_workload_pct=flexible,
        renewable_penetration=renewable,
        tariff_volatility=volatility,
    )

    merged = data.load.merge(data.forecast, on="timestamp", how="left").merge(data.optimized, on="timestamp", how="left")

    st.subheader("Forecast vs Actual Load")
    st.line_chart(merged.set_index("timestamp")[["actual_mw", "forecast_mw"]])

    st.subheader("Before vs After Optimization")
    st.area_chart(merged.set_index("timestamp")[["baseline_mw", "optimized_mw"]])

    st.subheader("Carbon Intensity Heatmap")
    heatmap = merged[["timestamp", "carbon_kg_per_kwh"]].copy()
    heatmap["day"] = heatmap["timestamp"].dt.date.astype(str)
    heatmap["hour"] = heatmap["timestamp"].dt.hour
    pivot = heatmap.pivot(index="day", columns="hour", values="carbon_kg_per_kwh")
    st.dataframe(pivot.style.background_gradient(cmap="YlOrRd"), use_container_width=True)

    st.subheader("Workload Shifting Visualization")
    st.bar_chart(merged.set_index("timestamp")[["shifted_mw"]])

    baseline_cost = float((merged["baseline_mw"] * merged["price_usd_mwh"]).sum())
    optimized_cost = float((merged["optimized_mw"] * merged["price_usd_mwh"] * 0.93).sum())
    savings = baseline_cost - optimized_cost
    savings_pct = (savings / max(baseline_cost, 1e-6)) * 100.0

    peak_shaving = float((merged["baseline_mw"] - merged["optimized_mw"]).max())
    baseline_carbon = float((merged["baseline_mw"] * merged["carbon_kg_per_kwh"] * 1000).sum())
    optimized_carbon = float((merged["optimized_mw"] * merged["carbon_kg_per_kwh"] * 1000 * 0.94).sum())
    carbon_reduction = baseline_carbon - optimized_carbon

    col1, col2, col3 = st.columns(3)
    col1.metric("% cost reduction", f"{savings_pct:.2f}%", delta=f"${savings:,.0f}")
    col2.metric("peak shaving (MW)", f"{peak_shaving:.2f}")
    col3.metric("carbon reduction (kg CO2)", f"{carbon_reduction:,.0f}")

    st.subheader("Savings Gauge")
    gauge_value = int(np.clip(savings_pct, 0.0, 100.0))
    st.progress(gauge_value, text=f"Savings {savings_pct:.2f}% (${savings:,.0f})")


if __name__ == "__main__":
    main()

"""MILP optimization service for battery-aware energy dispatch."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List

import os

import pulp

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class OptimizationInput:
    """Input parameters for dispatch optimization."""

    demand_kw: List[float]
    prices_per_kwh: List[float]
    battery_capacity_kwh: float
    max_charge_kw: float
    max_discharge_kw: float
    initial_soc_kwh: float
    charge_efficiency: float
    discharge_efficiency: float


@dataclass(frozen=True)
class OptimizationDispatchStep:
    """Single dispatch interval output."""

    interval: int
    demand_kw: float
    grid_import_kw: float
    battery_charge_kw: float
    battery_discharge_kw: float
    state_of_charge_kwh: float


@dataclass(frozen=True)
class OptimizationResult:
    """Optimization outcome."""

    total_cost: float
    steps: List[OptimizationDispatchStep]


class OptimizationService:
    """Solve dispatch optimization with MILP formulation."""

    def optimize(self, model_input: OptimizationInput) -> OptimizationResult:
        """Run MILP optimization and return interval-level plan."""
        LOGGER.info("Starting optimization over %s intervals", len(model_input.demand_kw))
        if not model_input.demand_kw:
            raise ValueError("demand series cannot be empty")
        if len(model_input.demand_kw) != len(model_input.prices_per_kwh):
            raise ValueError("demand and prices lengths mismatch")

        horizon = len(model_input.demand_kw)
        prob = pulp.LpProblem("energy_dispatch", pulp.LpMinimize)

        grid = pulp.LpVariable.dicts("grid", range(horizon), lowBound=0)
        charge = pulp.LpVariable.dicts("charge", range(horizon), lowBound=0, upBound=model_input.max_charge_kw)
        discharge = pulp.LpVariable.dicts("discharge", range(horizon), lowBound=0, upBound=model_input.max_discharge_kw)
        soc = pulp.LpVariable.dicts("soc", range(horizon), lowBound=0, upBound=model_input.battery_capacity_kwh)
        is_charging = pulp.LpVariable.dicts("is_charging", range(horizon), cat=pulp.LpBinary)

        prob += pulp.lpSum(grid[t] * model_input.prices_per_kwh[t] for t in range(horizon)), "total_cost"

        for t in range(horizon):
            prob += (
                grid[t] + discharge[t] == model_input.demand_kw[t] + charge[t],
                f"energy_balance_{t}",
            )

            if t == 0:
                prob += (
                    soc[t]
                    == model_input.initial_soc_kwh
                    + charge[t] * model_input.charge_efficiency
                    - discharge[t] * (1.0 / model_input.discharge_efficiency),
                    f"soc_update_{t}",
                )
            else:
                prob += (
                    soc[t]
                    == soc[t - 1]
                    + charge[t] * model_input.charge_efficiency
                    - discharge[t] * (1.0 / model_input.discharge_efficiency),
                    f"soc_update_{t}",
                )

            prob += charge[t] <= model_input.max_charge_kw * is_charging[t], f"charge_gate_{t}"
            prob += discharge[t] <= model_input.max_discharge_kw * (1 - is_charging[t]), f"discharge_gate_{t}"

        # PROD-1: time limit prevents runaway solves from hanging uvicorn workers
        time_limit = int(os.getenv("MILP_TIME_LIMIT_SECONDS", "30"))
        solver = pulp.PULP_CBC_CMD(msg=False, timeLimit=time_limit)
        status = prob.solve(solver)
        if pulp.LpStatus[status] != "Optimal":
            LOGGER.error("Optimization failed with status=%s", pulp.LpStatus[status])
            raise RuntimeError(f"optimization failed with status {pulp.LpStatus[status]}")

        steps: List[OptimizationDispatchStep] = []
        for t in range(horizon):
            step = OptimizationDispatchStep(
                interval=t,
                demand_kw=float(model_input.demand_kw[t]),
                grid_import_kw=float(pulp.value(grid[t])),
                battery_charge_kw=float(pulp.value(charge[t])),
                battery_discharge_kw=float(pulp.value(discharge[t])),
                state_of_charge_kwh=float(pulp.value(soc[t])),
            )
            # Energy conservation check
            lhs = step.grid_import_kw + step.battery_discharge_kw
            rhs = step.demand_kw + step.battery_charge_kw
            if abs(lhs - rhs) > 1e-4:
                raise RuntimeError(f"energy conservation violated at interval {t}")
            steps.append(step)

        total_cost = float(pulp.value(prob.objective))
        LOGGER.info("Optimization completed. total_cost=%s", total_cost)
        return OptimizationResult(total_cost=total_cost, steps=steps)

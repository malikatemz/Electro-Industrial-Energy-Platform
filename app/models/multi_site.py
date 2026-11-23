"""Multi-site energy optimization model with workload shifting."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import pulp

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class MultiSiteInput:
    """Input tensors for multi-site optimization."""

    load: list[list[float]]
    price: list[list[float]]
    renewable: list[list[float]]
    carbon_intensity: list[list[float]]
    capacity: list[float]
    transfer_capacity: list[list[float]]
    latency_penalty: list[list[float]]
    carbon_cost_per_kg: float


@dataclass(frozen=True)
class MultiSiteResult:
    """Optimization outputs for dispatch and transfers."""

    objective_value: float
    grid_import: list[list[float]]
    shifted_load: list[list[float]]
    transfer: list[list[list[float]]]


class MultiSiteOptimizer:
    """MILP optimizer for workload and energy balancing across sites."""

    def optimize(self, model_input: MultiSiteInput) -> MultiSiteResult:
        """Solve multi-site orchestration to minimize cost, carbon, and latency."""
        site_count = len(model_input.load)
        if site_count == 0:
            raise ValueError("At least one site is required")
        horizon = len(model_input.load[0])
        if horizon == 0:
            raise ValueError("At least one timestep is required")

        for matrix_name in ("price", "renewable", "carbon_intensity"):
            matrix = getattr(model_input, matrix_name)
            if len(matrix) != site_count:
                raise ValueError(f"{matrix_name} site count mismatch")
            if any(len(row) != horizon for row in matrix):
                raise ValueError(f"{matrix_name} horizon mismatch")

        if len(model_input.capacity) != site_count:
            raise ValueError("capacity count mismatch")
        if len(model_input.transfer_capacity) != site_count or any(
            len(row) != site_count for row in model_input.transfer_capacity
        ):
            raise ValueError("transfer_capacity must be site_count x site_count")

        prob = pulp.LpProblem("multi_site_dispatch", pulp.LpMinimize)

        grid = pulp.LpVariable.dicts("grid", (range(site_count), range(horizon)), lowBound=0)
        shifted = pulp.LpVariable.dicts("shifted", (range(site_count), range(horizon)), lowBound=0)
        transfer = pulp.LpVariable.dicts("transfer", (range(site_count), range(site_count), range(horizon)), lowBound=0)

        objective_terms: list[pulp.LpAffineExpression] = []
        for i in range(site_count):
            for t in range(horizon):
                energy_term = grid[i][t] * model_input.price[i][t]
                carbon_term = (
                    grid[i][t]
                    * model_input.carbon_intensity[i][t]
                    * model_input.carbon_cost_per_kg
                )
                objective_terms.append(energy_term + carbon_term)
                for j in range(site_count):
                    if i == j:
                        continue
                    objective_terms.append(transfer[i][j][t] * model_input.latency_penalty[i][j])

        prob += pulp.lpSum(objective_terms), "system_cost"

        for i in range(site_count):
            for t in range(horizon):
                inbound = pulp.lpSum(transfer[j][i][t] for j in range(site_count) if j != i)
                outbound = pulp.lpSum(transfer[i][j][t] for j in range(site_count) if j != i)

                prob += shifted[i][t] == model_input.load[i][t] - outbound + inbound, f"shift_balance_{i}_{t}"
                prob += grid[i][t] + model_input.renewable[i][t] >= shifted[i][t], f"power_balance_{i}_{t}"
                prob += shifted[i][t] <= model_input.capacity[i], f"capacity_{i}_{t}"

                for j in range(site_count):
                    if i == j:
                        prob += transfer[i][j][t] == 0, f"no_self_transfer_{i}_{t}"
                    else:
                        prob += transfer[i][j][t] <= model_input.transfer_capacity[i][j], f"transfer_cap_{i}_{j}_{t}"

        for t in range(horizon):
            total_original = sum(model_input.load[i][t] for i in range(site_count))
            prob += (
                pulp.lpSum(shifted[i][t] for i in range(site_count)) == total_original,
                f"energy_conservation_system_{t}",
            )

        status = prob.solve(pulp.PULP_CBC_CMD(msg=False))
        import os
        _time_limit = int(os.getenv("MILP_TIME_LIMIT_SECONDS", "30"))
        status = prob.solve(pulp.PULP_CBC_CMD(msg=False, timeLimit=_time_limit))
        if pulp.LpStatus[status] != "Optimal":
            raise RuntimeError(f"Optimization failed with status {pulp.LpStatus[status]}")

        grid_out: list[list[float]] = []
        shifted_out: list[list[float]] = []
        transfer_out: list[list[list[float]]] = []

        for i in range(site_count):
            grid_out.append([float(pulp.value(grid[i][t])) for t in range(horizon)])
            shifted_out.append([float(pulp.value(shifted[i][t])) for t in range(horizon)])
            transfer_matrix: list[list[float]] = []
            for j in range(site_count):
                transfer_matrix.append([float(pulp.value(transfer[i][j][t])) for t in range(horizon)])
            transfer_out.append(transfer_matrix)

        objective = float(pulp.value(prob.objective))
        LOGGER.info("Multi-site optimization complete with objective %.4f", objective)
        return MultiSiteResult(
            objective_value=objective,
            grid_import=grid_out,
            shifted_load=shifted_out,
            transfer=transfer_out,
        )

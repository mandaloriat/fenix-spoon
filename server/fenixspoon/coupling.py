"""Small, work-conjugate interfaces between independently discretised fields.

The structure supplies its constrained stiffness K. H samples free coordinates u
at the other physics' stations. Station loads are *resultants*, including any
quadrature weights. Their dual transfer H.T preserves discrete virtual work.
Only the reduced interface is dense. There is no mesh or solver registry dependency.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np


def _array(x, ndim):
    a = np.asarray(x, dtype=float)
    if a.ndim != ndim or not a.size or not np.isfinite(a).all():
        raise ValueError(f"expected a finite non-empty {ndim}D array")
    return a


def linear_transfer(nodes, stations) -> np.ndarray:
    """P1 interpolation. Keep constrained columns until reactions have been accounted for."""
    x = _array(nodes, 1)
    y = _array(stations, 1)
    if len(x) < 2 or np.any(np.diff(x) <= 0):
        raise ValueError("need at least two strictly increasing nodes")
    if min(y) < x[0] or max(y) > x[-1]:
        raise ValueError("stations outside the mesh")
    left = np.searchsorted(x, y, side="right").clip(1, len(x) - 1) - 1
    t = (y - x[left]) / (x[left + 1] - x[left])
    h = np.zeros((len(y), len(x)))
    i = np.arange(len(y))
    h[i, left], h[i, left + 1] = 1 - t, t
    return h


@dataclass(frozen=True)
class Equilibrium:
    state: np.ndarray
    loads: np.ndarray
    residual: float
    iterations: int


class StaticCoupling:
    """K u = H.T f(H u). Supports black-box iteration and exact affine feedback."""

    def __init__(self, stiffness, transfer):
        k, h = _array(stiffness, 2), _array(transfer, 2)
        n = h.shape[1]
        if k.shape != (n, n) or not np.allclose(k, k.T, rtol=1e-12, atol=0):
            raise ValueError("need a symmetric stiffness matching the free coordinates")
        try:
            self._lower = np.linalg.cholesky(k)
        except np.linalg.LinAlgError as e:
            raise ValueError("stiffness must be positive definite after constraints") from e
        self.k, self.h = k.copy(), h.copy()

    def _station(self, x):
        a = _array(x, 1)
        if a.size != self.h.shape[0]:
            raise ValueError("one value per interface station required")
        return a

    def _balance(self, u, loads, steps):
        lhs, rhs = self.k @ u, self.h.T @ loads
        scale = max(np.linalg.norm(lhs), np.linalg.norm(rhs))
        residual = float(np.linalg.norm(lhs - rhs) / scale) if scale else 0.0
        if not np.isfinite(residual):
            raise ArithmeticError("non-finite interface residual")
        return Equilibrium(u, loads, residual, steps)

    def iterate(self, response: Callable, *, relaxation=1.0, tolerance=1e-9, limit=200):
        """Under-relaxed staggered solves. Failure is numerical, not a stability test."""
        if not 0 < relaxation <= 1 or not 0 < tolerance < 1 or limit < 1:
            raise ValueError("invalid iteration controls")
        u = np.zeros(self.k.shape[0])
        for step in range(1, limit + 1):
            loads = self._station(response(self.h @ u))
            result = self._balance(u, loads, step)
            if result.residual <= tolerance:
                return result
            target = np.linalg.solve(self.k, self.h.T @ loads)
            u += relaxation * (target - u)
        raise ArithmeticError(f"iteration limit reached, relative residual {result.residual:g}")

    def affine(self, offset, slope):
        """Prepare local affine loads f = scale * (offset + slope * H u)."""
        return AffineFeedback(self, self._station(offset), self._station(slope))


class AffineFeedback:
    """Symmetric feedback pencil, factorised once for a sweep of non-negative scales."""

    def __init__(self, system: StaticCoupling, offset: np.ndarray, slope: np.ndarray):
        self.system = system
        self.offset = offset.copy()
        self.slope = slope.copy()
        # K = LL.T, W = L^-1 H.T. The smallest positive singular scale is
        # 1 / max(eig(W diag(slope) W.T)), including for mixed-sign slopes.
        w = np.linalg.solve(system._lower, system.h.T)
        values, vectors = np.linalg.eigh((w * slope) @ w.T)
        self._values = values
        self._basis = np.linalg.solve(system._lower.T, vectors)
        self._forcing = vectors.T @ (w @ offset)
        self.critical = float(1 / values[-1]) if values[-1] > 0 else None

    def solve(self, scale: float) -> Equilibrium:
        """Return the stable branch only. Re-evaluate the loads on the deformed state."""
        if not np.isfinite(scale) or scale < 0:
            raise ValueError("expected finite non-negative load scale")
        if self.critical is not None and scale >= self.critical:
            raise ValueError("at or above the first static instability")
        u = self._basis @ (scale * self._forcing / (1 - scale * self._values))
        loads = scale * (self.offset + self.slope * (self.system.h @ u))
        return self.system._balance(u, loads, 1)

"""Small, dense first-order systems. Times are physical, poles are in inverse time.

These functions run inside trusted Python code, independently of any geometry, API or
worker. Never accept a Python expression or a callback from a wire request.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import ceil, isfinite, log2

import numpy as np
from numpy.typing import ArrayLike, NDArray

Vector = NDArray[np.float64]
RHS = Callable[[float, Vector], ArrayLike]
Family = Callable[[float], ArrayLike]


def _real(data: ArrayLike, ndim: int) -> Vector:
    if np.iscomplexobj(data):
        raise ValueError("expected real values")
    array = np.asarray(data, dtype=float)
    if array.ndim != ndim or not array.size or not np.isfinite(array).all():
        raise ValueError(f"expected a nonempty finite array of dimension {ndim}")
    return array


def _matrix(data: ArrayLike) -> Vector:
    a = _real(data, 2)
    if a.shape[0] != a.shape[1]:
        raise ValueError("state matrix must be square")
    return a


def integrate(
    rhs: RHS, initial: ArrayLike, times: ArrayLike, *, max_step: float, max_steps: int = 1_000_000
) -> Vector:
    """Explicit RK4 for non-stiff systems, sampled exactly at increasing output times.

    Subdivide each requested interval into equal steps no larger than max_step.
    No automatic error control. Check convergence by halving max_step.
    """
    t = _real(times, 1)
    y = _real(initial, 1).copy()
    if not isfinite(max_step) or max_step <= 0 or np.any(np.diff(t) <= 0):
        raise ValueError("require increasing times and positive finite max_step")
    if not isinstance(max_steps, int) or max_steps < 1:
        raise ValueError("max_steps must be a positive integer")
    if t.size - 1 > max_steps:
        raise ValueError("step budget exceeded")
    out = np.empty((t.size, y.size))
    out[0] = y

    def derivative(at: float, state: Vector) -> Vector:
        # Keep stages independent even when rhs reuses a scratch buffer.
        f = _real(rhs(at, state.copy()), 1)
        if f.shape != y.shape:
            raise ValueError("derivative must match the initial state")
        return f.copy()

    with np.errstate(over="raise", invalid="raise"):
        for i in range(1, len(t)):
            interval = float(t[i] - t[i - 1])
            if interval / max_step > max_steps:
                raise ValueError("step budget exceeded")
            steps = max(1, ceil(interval / max_step))
            max_steps -= steps
            h = interval / steps
            for j in range(steps):
                at = t[i - 1] + j * h
                k1 = derivative(at, y)
                k2 = derivative(at + h / 2, y + h * k1 / 2)
                k3 = derivative(at + h / 2, y + h * k2 / 2)
                k4 = derivative(at + h, y + h * k3)
                y += h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
            out[i] = y
    return out


def transition(matrix: ArrayLike, dt: float) -> Vector:
    """Return exp(A dt) for a constant real system, including repeated poles.

    Scale to infinity norm <= 1/2, sum the series, then square back. For this
    norm the tail after degree 16 is bounded by exp(0.5) * 0.5**17 / 17!.
    Intended for small well-scaled models, not large sparse FE operators.
    """
    if not isfinite(dt) or dt < 0:
        raise ValueError("time step must be finite and nonnegative")
    with np.errstate(over="raise", invalid="raise"):
        a = _matrix(matrix) * dt
        norm = float(np.linalg.norm(a, ord=np.inf))
        scale = max(0, ceil(log2(norm)) + 1) if norm else 0
        if scale > 60:
            raise ValueError("rescale the state or shorten the time step")
        a /= 2**scale
        result = np.eye(len(a))
        term = result.copy()
        for k in range(1, 17):
            term = (term @ a) / k
            result += term
        for _ in range(scale):
            result = result @ result
    return result


@dataclass(frozen=True)
class Mode:
    """One real pole or the upper half of a complex conjugate pair."""

    growth: float
    omega: float

    @property
    def frequency(self) -> float:
        """Cycles per time unit."""
        return self.omega / (2 * np.pi)

    @property
    def damping(self) -> float | None:
        """Modal damping ratio. Undefined at the origin."""
        radius = float(np.hypot(self.growth, self.omega))
        return -self.growth / radius if radius else None


def modes(matrix: ArrayLike) -> list[Mode]:
    """Sort by descending real part. Include a conjugate pair only once."""
    poles = np.linalg.eigvals(_matrix(matrix))
    return sorted(
        (Mode(float(p.real), float(p.imag)) for p in poles if p.imag >= 0),
        key=lambda m: (-m.growth, m.omega),
    )


@dataclass(frozen=True)
class Crossing:
    lower: float
    upper: float
    mode: Mode

    @property
    def parameter(self) -> float:
        return self.lower / 2 + self.upper / 2


def first_instability(
    family: Family, grid: Iterable[float], *, tolerance: float = 1e-8
) -> Crossing | None:
    """Refine the first sampled stable to nonnegative spectral abscissa crossing.

    Requires a continuous family and a stable first sample. Choose a grid fine
    enough to separate crossings. Narrow unstable pockets between samples can be
    missed. The returned mode distinguishes a real instability from oscillation.
    """
    values = _real(list(grid), 1)
    if len(values) < 2 or np.any(np.diff(values) <= 0) or not isfinite(tolerance) or tolerance <= 0:
        raise ValueError("require an increasing grid and a positive finite tolerance")
    lo = float(values[0])
    if modes(family(lo))[0].growth >= 0:
        raise ValueError("start the scan in a stable region")
    for value in values[1:]:
        hi = float(value)
        if modes(family(hi))[0].growth >= 0:
            while hi - lo > tolerance:
                mid = lo / 2 + hi / 2
                if mid == lo or mid == hi:
                    raise ValueError("tolerance below parameter resolution")
                if modes(family(mid))[0].growth >= 0:
                    hi = mid
                else:
                    lo = mid
            return Crossing(lo, hi, modes(family(lo / 2 + hi / 2))[0])
        lo = hi
    return None

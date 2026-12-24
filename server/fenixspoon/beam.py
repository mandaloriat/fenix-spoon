"""Small distributed cantilevers, modal reduction and equilibrium cuts.

All coordinates are in metres, all rotations in radians. A clamped root and a
free tip are implicit in the coordinates. Use the same Gauss stations as the
torsion operator for loading, inertia and load recovery.
"""

import numpy as np

from .dynamics import transition
from .torsion import TorsionBeam


def mass_modes(k, mass, count):
    """Lowest mass-orthonormal columns and circular frequencies of an SPD pencil."""
    if not 1 <= count <= len(k):
        raise ValueError("invalid mode count")
    lower = np.linalg.cholesky(mass)
    a = np.linalg.solve(lower, k)
    a = np.linalg.solve(lower, a.T)
    lam, z = np.linalg.eigh((a + a.T) / 2)
    if lam[0] <= 0 or not np.isfinite(lam).all():
        raise ValueError("expected restrained positive stiffness")
    return np.linalg.solve(lower.T, z[:, :count]), np.sqrt(lam[:count])


def _hermite(n, length, xi):
    """Cubic displacement and curvature at local positions xi in [0,1]."""
    x = np.asarray(xi)
    h = np.column_stack(
        (
            1 - 3 * x**2 + 2 * x**3,
            length * x * (1 - x) ** 2,
            3 * x**2 - 2 * x**3,
            length * x**2 * (x - 1),
        )
    )
    b = (
        np.column_stack((12 * x - 6, length * (6 * x - 4), 6 - 12 * x, length * (6 * x - 2)))
        / length**2
    )

    def scatter(block):
        a = np.zeros((n, len(x), 2 * n + 2))
        for i in range(n):
            a[i, :, 2 * i : 2 * i + 4] = block
        return a.reshape(-1, 2 * n + 2)[:, 2:]

    return scatter(h), scatter(b)


def _positive(values, x):
    a = np.asarray(values, dtype=float)
    if a.shape != x.shape or not np.isfinite(a).all() or np.any(a <= 0):
        raise ValueError("need a positive finite value at each beam node")
    return a


class Cantilever:
    """Add Euler–Bernoulli bending and consistent inertia to a TorsionBeam.

    Independent bending and twist about coincident elastic and mass axes.
    EI, line mass and polar mass per length interpolate linearly between nodes.
    """

    def __init__(self, beam: TorsionBeam, ei, line_mass, polar_mass):
        self.beam = beam
        x = beam.nodes
        n = len(x) - 1
        length = x[-1] / n
        ei = _positive(ei, x)
        line_mass = _positive(line_mass, x)
        polar_mass = _positive(polar_mass, x)
        self.polar = np.interp(beam.stations, x, polar_mass)
        self.h, b = _hermite(n, length, beam.stations[:2] / length)
        self.g = beam.system.h
        kb = beam.weight * np.interp(beam.stations, x, ei)
        self.kb = (b.T * kb) @ b
        self.kt = beam.system.k
        # The product of two cubic functions and a linear density needs four points.
        xi, weights = np.polynomial.legendre.leggauss(4)
        xi = (xi + 1) / 2
        y = (x[:-1, None] + xi * length).ravel()
        u, _ = _hermite(n, length, xi)
        density = np.interp(y, x, line_mass) * np.tile(weights, n) * length / 2
        self.mb = (u.T * density) @ u
        # Recover cubic bending inertia at two cut stations by matching the four-point
        # resultant and first moment on each element, including at the clamped root.
        left, right = beam.stations[:2] / length
        ratio = (xi - left) / (right - left)
        transfer = np.stack((1 - ratio, ratio))
        self.inertia = (transfer @ ((u * density[:, None]).reshape(n, 4, -1))).reshape(
            2 * n, 2 * n
        ) / beam.weight
        self.mt = (self.g.T * (beam.weight * self.polar)) @ self.g

    def static_bending(self, load):
        """Nodal displacements under normal load per unit length, including root."""
        f = self.beam.weight * self.h.T @ np.asarray(load)
        return np.r_[0.0, np.linalg.solve(self.kb, f)[::2]]

    def cuts(self, force, torque):
        """Shear, bending and torsion at every node from net distributed loads.

        Last axis is the Gauss station. In dynamics include inertia and damping
        before cutting. An upward outboard force gives positive bending here.
        """
        x, y = self.beam.nodes, self.beam.stations

        def integral(a):
            if a.shape[-1] != len(y):
                raise ValueError("wrong number of station loads")
            pairs = a[..., ::2] + a[..., 1::2]
            totals = self.beam.weight * np.cumsum(pairs[..., ::-1], axis=-1)[..., ::-1]
            return np.concatenate((totals, np.zeros_like(totals[..., :1])), axis=-1)

        f = np.asarray(force)
        shear = integral(f)
        return shear, integral(f * y) - x * shear, integral(np.asarray(torque))


def cosine_pulse(stiffness, damping, force, dt: float, steps: int, duration_steps: int):
    """Unit-mass system, initially at rest. Exact sampled 1-cos pulse and ringdown.

    The constant load vector is scaled by (1 - cos(2 pi t / duration)) / 2.
    Augment the state with a constant and a harmonic oscillator during the pulse.
    Never time-step an explicit integrator at the animation frame rate.
    """
    k, d, f = (np.asarray(a, dtype=float) for a in (stiffness, damping, force))
    n = len(f)
    if k.shape != (n, n) or d.shape != (n, n) or f.shape != (n,):
        raise ValueError("incompatible reduced operators")
    if not 2 <= duration_steps <= steps or not 0 < dt < np.inf:
        raise ValueError("invalid pulse or time grid")
    omega = 2 * np.pi / (duration_steps * dt)
    a = np.zeros((2 * n + 3, 2 * n + 3))
    a[:n, n : 2 * n] = np.eye(n)
    a[n : 2 * n, :n] = -k
    a[n : 2 * n, n : 2 * n] = -d
    a[n : 2 * n, -3] = f / 2
    a[n : 2 * n, -2] = -f / 2
    a[-2, -1], a[-1, -2] = -omega, omega
    step = transition(a, dt)
    state = np.zeros((steps + 1, 2 * n + 3))
    state[0, -3:] = [1, 1, 0]
    for i in range(steps):
        if i == duration_steps:
            state[i, -3:] = 0
        state[i + 1] = step @ state[i]
    if not np.isfinite(state).all():
        raise ArithmeticError("nonfinite pulse response")
    u, v = state[:, :n], state[:, n : 2 * n]
    pulse = (state[:, -3] - state[:, -2]) / 2
    return u, v, pulse

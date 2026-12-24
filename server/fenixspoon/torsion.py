"""A clamped straight semi-wing. SI throughout, positive twist increases incidence.

Saint-Venant torsion, linear GJ between nodes, two Gauss stations per P1
element. Aerodynamic section coefficients are supplied by the caller.
"""

import numpy as np

from .coupling import StaticCoupling, linear_transfer


def torsion_matrix(span: float, rigidity, *, backend: str) -> np.ndarray:
    """Root-reduced stiffness in increasing span order. Serial, small interfaces only."""
    gj = np.asarray(rigidity, dtype=float)
    if gj.ndim != 1 or not 2 <= gj.size <= 513 or not np.all(np.isfinite(gj) & (gj > 0)):
        raise ValueError("expected 2 to 513 positive finite nodal rigidities")
    if not np.isfinite(span) or span <= 0:
        raise ValueError("expected a positive finite length")
    n = len(gj) - 1
    if backend == "numpy":
        # Independent exact integration for the lightweight reference implementation.
        d = np.diff(np.eye(n + 1), axis=0)[:, 1:]
        weights = (gj[1:] + gj[:-1]) * (n / (2 * span))
        return (d.T * weights) @ d
    if backend != "dolfinx":
        raise ValueError("expected numpy or dolfinx")

    import ufl
    from dolfinx import fem, mesh
    from mpi4py import MPI

    domain = mesh.create_interval(MPI.COMM_SELF, n, [0.0, float(span)])
    space = fem.functionspace(domain, ("Lagrange", 1))
    order = np.argsort(space.tabulate_dof_coordinates()[:, 0])
    field = fem.Function(space)
    field.x.array[order] = gj
    u, v = ufl.TrialFunction(space), ufl.TestFunction(space)
    form = fem.form(field * ufl.inner(ufl.grad(u), ufl.grad(v)) * ufl.dx)
    matrix = fem.assemble_matrix(form)
    matrix.scatter_reverse()
    free = order[1:]
    return matrix.to_dense().real[np.ix_(free, free)]


class TorsionBeam:
    """Integrate section moments per unit span about the elastic axis."""

    def __init__(self, span: float, rigidity, *, backend: str = "dolfinx"):
        k = torsion_matrix(span, rigidity, backend=backend)
        n = len(k)
        self.nodes = np.linspace(0, span, n + 1)
        self.weight = span / (2 * n)
        offsets = 1 + np.array([-1, 1]) / np.sqrt(3)
        self.stations = (self.nodes[:-1, None] + self.weight * offsets).ravel()
        h = linear_transfer(self.nodes, self.stations)
        self.system = StaticCoupling(k, h[:, 1:])

    def feedback(self, moment, derivative):
        """Both inputs per unit dynamic pressure, derivative per radian.

        The critical scale is a pressure in Pa. Include the chord squared factor
        and the actual rigid incidence in the moment before calling.
        """
        return self.system.affine(
            np.asarray(moment) * self.weight, np.asarray(derivative) * self.weight
        )

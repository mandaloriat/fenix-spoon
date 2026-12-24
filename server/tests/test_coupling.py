import numpy as np
import pytest

from fenixspoon.coupling import StaticCoupling, linear_transfer
from fenixspoon.torsion import TorsionBeam, torsion_matrix


def test_transfer_keeps_resultant_first_moment_and_work():
    x = np.array([0, 0.1, 0.8, 1])
    y = np.array([1, 0, 0.4, 0.1, 0.7])
    h = linear_transfer(x, y)
    f = np.array([1, 2, -4, 3, 5])
    u = np.array([-3, 4, 1, 8])
    assert (h.T @ f).sum() == pytest.approx(f.sum())
    assert x @ (h.T @ f) == pytest.approx(y @ f)
    assert u @ (h.T @ f) == pytest.approx((h @ u) @ f)


@pytest.mark.parametrize("x,y", [([0], [0]), ([1, 1], [1]), ([0, 1], [2]), ([0, 1], [np.nan])])
def test_bad_mesh(x, y):
    with pytest.raises(ValueError):
        linear_transfer(x, y)


def test_iteration_failure_is_not_static_instability():
    s = StaticCoupling([[2]], [[1]])
    feedback = s.affine([3], [-4])
    assert feedback.critical is None
    with pytest.raises(ArithmeticError):
        s.iterate(lambda x: 3 - 4 * x, limit=8)
    relaxed = s.iterate(lambda x: 3 - 4 * x, relaxation=0.25)
    np.testing.assert_allclose(relaxed.state, feedback.solve(1).state)
    assert relaxed.residual <= 1e-9


def test_mixed_signs_and_non_diagonal_stiffness():
    k = np.array([[3, -1], [-1, 2]])
    h = np.array([[1, 0], [0.5, 0.5], [0, 1]])
    f = np.array([1, 2, 3])
    d = np.array([1, -3, 2])
    s = StaticCoupling(k, h)
    p = s.affine(f, d)
    a = (h.T * d) @ h
    assert np.linalg.det(k - p.critical * a) == pytest.approx(0, abs=1e-12)
    result = p.solve(0.1)
    np.testing.assert_allclose(result.state, np.linalg.solve(k - 0.1 * a, 0.1 * h.T @ f))
    assert result.residual < 1e-13
    for q in (p.critical, 2 * p.critical, -1, np.nan):
        with pytest.raises(ValueError):
            p.solve(q)


def test_reject_unrestrained_and_incompatible_systems():
    with pytest.raises(ValueError):
        StaticCoupling([[0]], [[1]])
    with pytest.raises(ValueError):
        StaticCoupling([[1]], [[1, 2]])
    with pytest.raises(ValueError):
        StaticCoupling([[1]], [[1]]).affine([0, 1], [0])
    with pytest.raises(ValueError):
        torsion_matrix(1, [1, -1], backend="numpy")


def uniform(backend, n):
    length, gj, slope, alpha = 4, 6000, 0.75, 0.025
    beam = TorsionBeam(length, np.full(n + 1, gj), backend=backend)
    d = np.full(2 * n, slope)
    p = beam.feedback(alpha * d, d)
    exact = (np.pi / (2 * length)) ** 2 * gj / slope
    q = exact * 0.4
    result = p.solve(q)
    # Free-end equilibrium theta(L) = alpha * (sec(kL) - 1).
    tip = alpha * (1 / np.cos(np.sqrt(q * slope / gj) * length) - 1)
    assert result.state[-1] == pytest.approx(tip, rel=1 / n**2)
    assert result.residual < 1e-10
    return p.critical / exact - 1


def test_quadratic_convergence_to_continuous_divergence():
    errors = [uniform("numpy", n) for n in (8, 16, 32, 64)]
    assert errors[-1] < 0.000051
    np.testing.assert_allclose(np.divide(errors[:-1], errors[1:]), 4, rtol=0.005)


@pytest.mark.fenics
def test_dolfinx_variable_gj_and_uniform_benchmark():
    pytest.importorskip("dolfinx")
    gj = [4000, 6000, 3000, 2500, 1800]
    np.testing.assert_allclose(
        torsion_matrix(3, gj, backend="dolfinx"),
        torsion_matrix(3, gj, backend="numpy"),
        atol=1e-9,
    )
    assert abs(uniform("dolfinx", 64)) < 0.000051

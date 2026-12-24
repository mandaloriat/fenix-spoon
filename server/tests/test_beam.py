import numpy as np
import pytest

from fenixspoon.beam import Cantilever, cosine_pulse, mass_modes
from fenixspoon.torsion import TorsionBeam


def model(backend="numpy", n=24):
    one = np.ones(n + 1)
    return Cantilever(
        TorsionBeam(4, 12000 * one, backend=backend), 150000 * one, 6 * one, 0.3 * one
    )


def test_uniform_load_and_all_cuts():
    beam = model()
    x = beam.beam.nodes
    f = np.full_like(beam.beam.stations, 230.0)
    v, m, t = beam.cuts(f, 2 * f)
    np.testing.assert_allclose(v, 230 * (4 - x))
    np.testing.assert_allclose(m, 115 * (4 - x) ** 2)
    np.testing.assert_allclose(t, 2 * v)
    np.testing.assert_allclose(
        beam.static_bending(f), 230 * x**2 * (96 - 16 * x + x * x) / (24 * 150000)
    )
    with pytest.raises(ValueError):
        beam.cuts(f[:-1], f)


@pytest.mark.parametrize("n", [8, 24, 64])
def test_bending_and_twist_modes(n):
    beam = model(n=n)
    for k, m, expected in [
        (beam.kb, beam.mb, (1.875104 / 4) ** 2 * np.sqrt(150000 / 6)),
        (beam.kt, beam.mt, np.pi / 8 * np.sqrt(12000 / 0.3)),
    ]:
        phi, w = mass_modes(k, m, 4)
        np.testing.assert_allclose(phi.T @ m @ phi, np.eye(4), atol=1e-10)
        assert w[0] == pytest.approx(expected, rel=0.2 / n**2)
        np.testing.assert_allclose(phi.T @ k @ phi, np.diag(w**2), atol=2e-3, rtol=2e-6)


def test_pulse_and_free_response_agree_under_refinement():
    # A free mass receives unit impulse and travels one metre during the two-second pulse.
    for count in (100, 200):
        u, v, g = cosine_pulse([[0]], [[0]], [1], 2 / count, count * 2, count)
        assert g[count // 2] == pytest.approx(1)
        np.testing.assert_allclose(g[count:], 0, atol=1e-12)
        np.testing.assert_allclose(v[count:], 1, atol=1e-12)
        assert u[count, 0] == pytest.approx(1)
        assert u[-1, 0] == pytest.approx(3)
    with pytest.raises(ValueError):
        cosine_pulse([[2]], [[1]], [1], 0, 5, 4)


@pytest.mark.fenics
def test_modal_reduction_on_dolfinx_beam():
    pytest.importorskip("dolfinx")
    real = model("dolfinx")
    ref = model()
    np.testing.assert_allclose(
        mass_modes(real.kt, real.mt, 5)[1], mass_modes(ref.kt, ref.mt, 5)[1], rtol=1e-7
    )


def test_inertial_cuts_keep_first_moment_for_a_cubic_shape():
    beam = model(backend="numpy", n=8)
    x = beam.beam.nodes[1:]
    acceleration = np.column_stack((x**3, 3 * x**2)).ravel()
    f = beam.inertia @ acceleration
    v, m, _ = beam.cuts(f, np.zeros_like(f))
    assert v[0] == pytest.approx(6 * 4**4 / 4)
    assert m[0] == pytest.approx(6 * 4**5 / 5)

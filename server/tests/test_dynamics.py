import numpy as np
import pytest

from fenixspoon.dynamics import first_instability, integrate, modes, transition


def test_nonuniform_forced_motion_and_scratch_storage():
    scratch = np.zeros(2)

    def rhs(t, state):
        scratch[:] = state[1], 6 * t
        return scratch

    times = np.array([0, 0.03, 0.8, 2])
    initial = np.array([1.0, 0.0])
    states = integrate(rhs, initial, times, max_step=0.11)
    np.testing.assert_allclose(states, np.column_stack((1 + times**3, 3 * times**2)), atol=1e-13)
    np.testing.assert_array_equal(initial, [1, 0])


def test_fourth_order_for_nonlinear_equation():
    def error(step):
        y = integrate(lambda t, x: -x * x, [1], [0, 1], max_step=step)
        return abs(y[-1, 0] - 0.5)

    assert 13 < error(0.05) / error(0.025) < 19


def test_transition_handles_jordan_block_and_rotation():
    a = [[-1, 12], [0, -1]]
    np.testing.assert_allclose(
        transition(a, 2), np.exp(-2) * np.array([[1, 24], [0, 1]]), rtol=2e-13
    )
    np.testing.assert_allclose(transition([[0, -1], [1, 0]], np.pi), -np.eye(2), atol=1e-14)
    np.testing.assert_array_equal(transition(a, 0), np.eye(2))


def test_growth_damping_frequency_and_real_poles():
    slow, fast = modes([[-3, -4, 0], [4, -3, 0], [0, 0, -8]])
    assert slow.damping == pytest.approx(0.6)
    assert slow.frequency == pytest.approx(2 / np.pi)
    assert fast.omega == 0 and fast.growth == -8
    assert modes([[0]])[0].damping is None


def test_oscillatory_real_and_absent_crossings():
    def family(x):
        return [[x - 1.22, -7], [7, x - 1.22]]

    hit = first_instability(family, [0, 1, 1.4, 2])
    assert hit.lower <= 1.22 <= hit.upper and hit.upper - hit.lower <= 1e-8
    assert hit.mode.omega == pytest.approx(7)
    assert first_instability(family, [0, 1]) is None
    hit = first_instability(lambda x: [[x - 1]], [0, 1, 2])
    assert hit.mode.omega == 0 and hit.upper == 1
    with pytest.raises(ValueError):
        first_instability(family, [2, 3])


@pytest.mark.parametrize("bad", [[], [[1, 2]], [[np.inf]], [[1j]]])
def test_bad_systems(bad):
    with pytest.raises(ValueError):
        transition(bad, 1)
    with pytest.raises(ValueError):
        modes(bad)


def test_integration_limits():
    for h, t in [(0, [0, 1]), (1, [2, 1]), (1, [0, 0]), (np.nan, [0, 1]), (0.001, [0, 1, 3])]:
        with pytest.raises(ValueError):
            integrate(lambda t, x: x, [1], t, max_step=h, max_steps=1000)
    for result in [[np.nan], [1, 2], [[1]]]:
        with pytest.raises(ValueError):
            integrate(lambda t, x, r=result: r, [1], [0, 1], max_step=0.1)

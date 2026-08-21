"""Solver adapters. Importing this package populates the registry with every
solver whose dependencies are available in the current environment."""

from . import mock_conduction3d as _mock_conduction3d  # noqa: F401  (registers itself)
from . import mock_elasticity as _mock_elasticity  # noqa: F401
from . import mock_electrostatics as _mock_electrostatics  # noqa: F401
from . import mock_heat as _mock_heat  # noqa: F401
from . import mock_heat_nonlinear as _mock_heat_nonlinear  # noqa: F401
from . import mock_laplace as _mock_laplace  # noqa: F401
from . import mock_magnetostatics as _mock_magnetostatics  # noqa: F401
from . import mock_modal as _mock_modal  # noqa: F401
from . import mock_transient_heat as _mock_transient_heat  # noqa: F401
from .base import (
    ArtifactSpec,
    CapabilityExample,
    CapabilityFeatures,
    ConvergenceNotReached,
    ConvergenceSpec,
    JobCancelled,
    MetricSpec,
    ProgressEvent,
    Solver,
    SolverContext,
    SolverInfo,
    SolverResult,
    check_declared_convergence,
    fill_declared_metrics,
)
from .registry import available_solvers, get_solver, register, registered_solvers

# The FEniCSx adapters register only if dolfinx + gmsh import cleanly.
try:
    from . import dolfinx_conduction3d as _dolfinx_conduction3d  # noqa: F401
    from . import dolfinx_elasticity as _dolfinx_elasticity  # noqa: F401
    from . import dolfinx_electrostatics as _dolfinx_electrostatics  # noqa: F401
    from . import dolfinx_heat as _dolfinx_heat  # noqa: F401
    from . import dolfinx_heat_nonlinear as _dolfinx_heat_nonlinear  # noqa: F401
    from . import dolfinx_magnetostatics as _dolfinx_magnetostatics  # noqa: F401
    from . import dolfinx_modal as _dolfinx_modal  # noqa: F401
    from . import dolfinx_poisson as _dolfinx_poisson  # noqa: F401
    from . import dolfinx_transient_heat as _dolfinx_transient_heat  # noqa: F401
except ImportError:  # pragma: no cover - exercised only without dolfinx
    pass

# Third-party adapters last, so the built-ins own their names and a plugin cannot take one by
# importing first. Failures are recorded rather than raised — see `plugins.py` for why a
# stranger's broken import must not be this server's outage.
from .plugins import PluginLoad, load_plugins, plugin_loads  # noqa: E402

load_plugins()

__all__ = [
    "ArtifactSpec",
    "CapabilityExample",
    "CapabilityFeatures",
    "ConvergenceNotReached",
    "ConvergenceSpec",
    "JobCancelled",
    "MetricSpec",
    "PluginLoad",
    "ProgressEvent",
    "Solver",
    "SolverContext",
    "SolverInfo",
    "SolverResult",
    "available_solvers",
    "check_declared_convergence",
    "fill_declared_metrics",
    "get_solver",
    "load_plugins",
    "plugin_loads",
    "register",
    "registered_solvers",
]

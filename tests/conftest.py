import warnings

import pytest

from biobb_mcp.catalog.load import load_catalog

warnings.filterwarnings("ignore", category=SyntaxWarning)


@pytest.fixture(scope="session")
def catalog():
    return load_catalog()


@pytest.fixture(autouse=True)
def _bundles(tmp_path, monkeypatch):
    """Each test writes bundles to its own folder."""
    import biobb_mcp.server as srv
    monkeypatch.setenv("BIOBB_MCP_BUNDLES_DIR", str(tmp_path / "bundles"))
    monkeypatch.setenv("BIOBB_MCP_DOWNLOAD_URL", "http://testserver/downloads")
    monkeypatch.setattr(srv, "_state", None)
    yield
    monkeypatch.setattr(srv, "_state", None)

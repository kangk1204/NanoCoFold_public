"""Do not coerce malformed complex input fields into scientific data."""
import pytest
from fastapi.testclient import TestClient

from nanocofold.complex import proteins, validate_settings
from nanocofold.platform.app import create_app


def test_non_text_sequence_is_not_a_protein(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url="http://localhost") as c:
        c.headers["x-platform-token"] = app.state.token
        r = c.post("/api/inputs/complex", json={"proteins":[{"sequence":False},{"sequence":"KLMNPQ"}]})
        assert 400 <= r.status_code < 500, (r.status_code, r.json().get("review",{}).get("proteins"))
        assert not list((tmp_path/"inputs").glob("*/platform_input.json"))
    assert proteins([{"sequence":"false"},{"sequence":"KLMNPQ"}])[0]["sequence"] == "FALSE"


@pytest.mark.parametrize("settings", [{"seeds":[[42]]}, {"engine":[]},
                                      {"comparison_engines":[["boltz2"]]},
                                      {"comparison_engines":["boltz2"], "msa_source":{}}])
def test_invalid_complex_setting_type_is_a_user_error(settings):
    with pytest.raises(ValueError):
        validate_settings(settings)

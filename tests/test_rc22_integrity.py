"""Local access and data integrity on an isolated, workerless server."""
import json
from fastapi.testclient import TestClient
from nanocofold.platform.app import create_app
from nanocofold.config import read_config_yaml
import pytest

def test_personal_bootstrap_and_no_inherited_practice(tmp_path):
    app=create_app(tmp_path,start_workers=False)
    with TestClient(app,base_url='http://127.0.0.1') as c:
        assert app.state.token not in c.get('/').text
        assert c.post('/personal/open',headers={'x-start-key':'invalid'}).status_code == 403
        assert c.post('/personal/open',headers={'x-start-key':app.state.start_key}).status_code == 204
        assert app.state.token in c.get('/').text
        c.headers['x-platform-token']=app.state.token
        draft={'version':1,'fields':{'mock':True,'mode':'screen'}}
        (tmp_path/'platform_draft_v1.json').write_text(json.dumps(draft))
        assert 'mock' not in c.get('/api/draft').json()['fields']
        assert c.post('/api/draft',json=draft).is_success
        assert 'mock' not in json.loads((tmp_path/'platform_draft_v1.json').read_text())['fields']
        assert c.post('/api/msa-consent',json={'allowed':True}).is_success
        assert c.get('/api/msa-consent').json()['allowed']
        c.cookies.clear()
        assert not c.get('/api/msa-consent').json()['allowed']

def test_reject_recursion_and_expansion():
    for text in ['a: &x [*x]', 'a: &x [1,2,3]\nb: ['+', '.join(['*x']*26000)+']']:
        with pytest.raises(ValueError):
            read_config_yaml(text)


def test_explicit_protein_confirmation_for_ambiguous_input():
    from argparse import Namespace
    from nanocofold.cli import _sequence_input_hint
    args=Namespace(confirm_protein=False)
    with pytest.raises(ValueError,match="confirm-protein"):
        _sequence_input_hint(args, "input", "ACGT"*12)
    args.confirm_protein=True
    _sequence_input_hint(args, "input", "ACGT"*12)
    assert len(args.config_warnings)==1

"""Runtime keys must predict the worker's device without changing the parent."""
import os
import pytest
from nanocofold import provenance
from nanocofold.platform import gpu_admission, result_catalog as catalog
from nanocofold.platform.jobs import JobManager
from nanocofold.config import load_config

UUID = 'GPU-11111111-2222-3333-4444-555555555555'
OTHER = UUID[:-1] + '6'


@pytest.mark.parametrize('selector', [UUID, '0'])
def test_submit_matches_worker_without_gpu_env(tmp_path, monkeypatch, selector):
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    monkeypatch.delenv('NANOCOFOLD_ALLOWED_GPUS', raising=False)
    monkeypatch.setattr(gpu_admission, 'shared_snapshot', lambda _: (UUID,'0',12000,11000,0,{}))
    monkeypatch.setattr(catalog, '_package_identity', lambda: {'version':'fixture'})
    monkeypatch.setattr(catalog.diagnostics, '_engine_weights', lambda *args: {'ok':True})
    def runtime(cfg, engine, env=None, env_vars=None):
        return {'environment':dict({'CUDA_VISIBLE_DEVICES':os.getenv('CUDA_VISIBLE_DEVICES'),
                                    'TORCH_HOME':os.getenv('TORCH_HOME')}, **(env_vars or {})),
                'weights':[{'sha256':'a'*64}], 'python':{'sha256':'b'*64},
                'source':{str(tmp_path/'boltz'/'model.py'):'c'*64},
                'support':{'molecules':{'file_count':1}}}
    monkeypatch.setattr(provenance, 'runtime_identity', runtime)
    m = JobManager(tmp_path)
    try:
        j=m.create({'gpu':selector,'mode':'complex','mock':False,'config':{
            'target':{'sequence':'ACDEFG'},'run':{'mode':'complex','seed':42},'complex':{'engine':'boltz2','msa':'empty',
            'proteins':[{'name':'A','sequence':'ACDEFG'}, {'name':'B','sequence':'KLMNPQ'}]}}})
        assert 'CUDA_VISIBLE_DEVICES' not in os.environ
        cfg=load_config(j['config_path'])
        key=j['execution_identity']
        assert key['reusable'],key['reasons']
        monkeypatch.setenv('CUDA_VISIBLE_DEVICES', UUID)
        assert catalog.build_identity(tmp_path,cfg,UUID)['digest']==key['digest']
        with monkeypatch.context() as changed:
            changed.setenv("CUDA_VISIBLE_DEVICES", OTHER)
            assert catalog.build_identity(tmp_path, cfg, UUID)["digest"] != key["digest"]
            assert catalog.build_identity(tmp_path, cfg, OTHER)["digest"] != key["digest"]
            assert catalog.build_identity(tmp_path, cfg, UUID, planned_worker=True)["digest"] == key["digest"]
        assert catalog.assigned_gpu({"gpu":"0","gpu_reading":{"uuid":OTHER}})==OTHER
        monkeypatch.setenv('TORCH_HOME','changed')
        assert catalog.build_identity(tmp_path,cfg,UUID)['digest']!=key['digest']
    finally:
        m.close()


def test_unreadable_gpu_cannot_authorize_reuse(tmp_path, monkeypatch):
    from xml.etree.ElementTree import ParseError
    def unavailable(_):
        raise ParseError("bad device telemetry")
    monkeypatch.setattr(gpu_admission, "shared_snapshot", unavailable)
    monkeypatch.delenv("NANOCOFOLD_ALLOWED_GPUS", raising=False)
    m = JobManager(tmp_path)
    try:
        j=m.create({"mode":"complex","gpu":"0","mock":False,"config":{
            "target":{"sequence":"ACDEFG"},"complex":{"engine":"boltz2","msa":"empty",
            "proteins":[{"name":"A","sequence":"ACDEFG"},{"name":"B","sequence":"KLMNPQ"}]}}})
        assert j["state"]=="queued" and not j["execution_identity"]["reusable"]
    finally:
        m.close()

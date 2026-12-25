from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from backend import pilot_budget as budget


@pytest.fixture
def enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(budget.studio, 'storage', lambda: tmp_path)
    monkeypatch.setattr(budget.time, 'time', lambda: budget.START + 100)
    with budget.database() as db:
        db.execute('INSERT INTO policy VALUES(1,1)')


def test_concurrent_writes_cannot_exceed_writing_allowance(enabled):
    def attempt(_):
        try:
            return budget.reserve('writing', 100, 'guide') is not None
        except HTTPException as error:
            assert error.status_code == 402
            return False
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(attempt, range(40))) == 25
    assert budget.snapshot()['reserved_ceiling_cents'] == 2500


def test_periods_and_held_reserve(enabled):
    budget.reserve('writing', 2500, 'bounded', now=budget.START+1)
    budget.reserve('research', 1000, 'bounded', now=budget.START+1)
    with pytest.raises(HTTPException):
        budget.reserve('research', 1, 'over', now=budget.START+1)
    budget.reserve('writing', 2500, 'bounded', now=budget.START+budget.PERIOD+1)
    assert budget.snapshot()['reserved_ceiling_cents'] == 6000
    with pytest.raises(ValueError):
        budget.reserve('reserve', 1, 'not authorized')
    for now in (budget.START-1, budget.END):
        with pytest.raises(HTTPException):
            budget.reserve('writing', 1, 'outside dates', now=now)


def test_pause_and_reactivation_never_reset_spending(enabled):
    budget.reserve('writing', 100, 'possibly billed')
    with budget.database() as db:
        db.execute('UPDATE policy SET enabled=0')
    with pytest.raises(HTTPException):
        budget.reserve('writing', 100, 'paused')
    with budget.database() as db:
        db.execute('UPDATE policy SET enabled=1')
    assert budget.snapshot()['reserved_ceiling_cents'] == 100


def test_unknown_model_and_oversize_fail_before_reservation(enabled, monkeypatch):
    for model, text, tokens in [('other', 'x', 4000), ('gpt-4o', 'x'*16001, 4000), ('gpt-4o', 'x', 4001)]:
        with pytest.raises(HTTPException):
            budget.writing(model, text, tokens)
    monkeypatch.setenv('OPENAI_BASE_URL', 'https://other.example')
    with pytest.raises(HTTPException):
        budget.writing('gpt-4o', 'x', 4000)
    assert budget.snapshot()['reserved_ceiling_cents'] == 0


def test_writer_timeout_is_reserved_once_and_never_retried(enabled, monkeypatch):
    from backend import auto_guide
    import openai
    calls=[]
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['max_retries']==0
            self.chat=self.completions=self
        def create(self, **kwargs):
            calls.append(kwargs)
            raise TimeoutError('uncertain')
    monkeypatch.setattr(openai, 'OpenAI', Client)
    monkeypatch.setenv('OPENAI_MODEL', 'gpt-4o')
    monkeypatch.delenv('OPENAI_BASE_URL', raising=False)
    with pytest.raises(TimeoutError):
        auto_guide.ask(auto_guide.Reading, 'Read this.', 'How do I organize a small closet?')
    assert len(calls)==1
    assert 0 < budget.snapshot()['reserved_ceiling_cents'] < 25


def test_hosted_status_private_and_activation_same_origin(enabled, monkeypatch):
    monkeypatch.setenv('TRAFFICLIFT_HOSTED_VIDEO','1')
    monkeypatch.setenv('TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN','a'*40)
    app=FastAPI();app.include_router(budget.router)
    client=TestClient(app,base_url='https://trafficlift-pro.onrender.com')
    assert client.get('/api/v1/pilot-budget').status_code==401
    token={'x-trafficlift-video-token':'a'*40}
    assert client.post('/api/v1/pilot-budget/activate',headers=token).status_code==403
    response=client.get('/api/v1/pilot-budget',headers=token)
    assert response.status_code==200 and 'no-store' in response.headers['cache-control']
    token['origin']='https://trafficlift-pro.onrender.com'
    assert client.post('/api/v1/pilot-budget/activate',headers=token).status_code==200


def test_unconfigured_research_does_not_create_storage_and_missing_active_ledger_blocks(tmp_path,monkeypatch):
    directory=tmp_path/'not-created'
    monkeypatch.setattr(budget.studio,'storage',lambda:directory)
    assert budget.research() is None
    assert not directory.exists()
    directory.mkdir()
    (directory/'pilot-budget-required').write_text('required')
    with pytest.raises(HTTPException) as error:
        budget.research()
    assert error.value.status_code==503
    with pytest.raises(HTTPException):
        budget.snapshot()
    assert not (directory/'pilot-budget.sqlite3').exists()

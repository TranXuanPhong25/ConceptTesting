from pathlib import Path

from src.models import environment


def test_environment_sources_only_the_openrouter_key(tmp_path, monkeypatch, capsys):
    import os

    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'research_env.sh').write_text('export RESEARCH_FIXTURE_SECRET=fixture\n')
    (scripts / 'openrouter_env.sh').write_text('export OPENROUTER_API_KEY=fixture-key\necho fixture-key\n')
    monkeypatch.setenv('OPENROUTER_API_KEY', '')
    monkeypatch.delenv('RESEARCH_FIXTURE_SECRET', raising=False)
    environment.load_model_environment(tmp_path, 'openrouter')
    assert os.environ['OPENROUTER_API_KEY'] == 'fixture-key'
    assert 'RESEARCH_FIXTURE_SECRET' not in os.environ
    assert capsys.readouterr() == ('', '')


def test_private_endpoint_profiles_are_unique_even_when_artifact_leaf_is_run(tmp_path,monkeypatch):
    home=tmp_path/'home';source=home/'.config/concepttester/final-qwen.env'
    source.parent.mkdir(parents=True)
    source.write_text('export FINAL_BASE_URL=http://fixture.invalid/v1\nexport FINAL_API_KEY=fixture-secret\nexport FINAL_MODEL=old\n')
    monkeypatch.setattr(Path,'home',lambda:home)
    monkeypatch.setenv('FINAL_ENDPOINT_ENV_FILE',str(source))
    old=source.read_bytes()
    first=environment.private_endpoint(tmp_path/'first/run','fixture-model')
    second=environment.private_endpoint(tmp_path/'second/run','fixture-model')
    assert first!=second and first.stat().st_mode&0o777==0o600
    assert 'fixture-secret' in first.read_text() and 'FINAL_MODEL=fixture-model' in first.read_text()
    assert source.read_bytes()==old

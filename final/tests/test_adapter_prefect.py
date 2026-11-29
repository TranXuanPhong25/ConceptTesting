"""Run with final/.venv_orchestration: Prefect artifact transport is isolated."""
import asyncio
import json
import importlib.util

import pytest

pytestmark = pytest.mark.skipif(importlib.util.find_spec('prefect') is None, reason='Prefect uses the orchestration venv')


@pytest.mark.parametrize('legacy_report', [False, True])
def test_adapter_attachment_handles_its_own_schema(tmp_path, monkeypatch, legacy_report):
    from final.src.orchestration import benchmark_adapters as module
    (tmp_path/'config_snapshot.json').write_text('{"dataset":"mbpp"}')
    result = {'tasks': 1, 'evaluated_base_pass': 3, 'arms': {'plain': {'detected': 1}}}
    (tmp_path/'result_digest.json').write_text(json.dumps(result))
    if legacy_report:
        (tmp_path/'REPORT.md').write_text('Kết quả fixture, không phải benchmark.')
    published = []
    async def publish(**values): published.append(values)
    monkeypatch.setattr(module, 'create_markdown_artifact', publish)
    monkeypatch.setattr(module, 'create_table_artifact', publish)
    assert asyncio.run(module.attach_adapter_outputs(tmp_path)) == result
    report = next(row['markdown'] for row in published if row['key'] == 'adapter-report')
    expected = 'Kết quả fixture' if legacy_report else 'Đã chấm 3 base-pass PUT trên 1 task'
    assert expected in report

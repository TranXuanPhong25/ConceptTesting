"""Publish modular reports from saved JSON artifacts without invoking model or native evaluation."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

try:
    from final.src.orchestration import flows
except ImportError:
    pytest.skip('Uses the isolated orchestration environment', allow_module_level=True)


def test_completed_modular_report_is_published_from_json(tmp_path):
    counts = {'valid_inputs': 7, 'tested_base_pass': 3, 'detected': 1, 'tasks_detected': 1}
    summary = {
        'scored_tasks': 1, 'expected_tasks': 1, 'generated': 3, 'base_pass': 3,
        'evaluated_base_pass': 3, 'tested_base_pass': 3, 'arms': {'plain': counts},
        'comparisons': [], 'writer_calls': {}, 'tester_calls': {}, 'diagnostics': {}, 'skips': [],
    }
    (tmp_path / 'modular_summary.json').write_text(json.dumps(summary))
    (tmp_path / 'result_digest.json').write_text(json.dumps({'arms': summary['arms']}))
    publish = AsyncMock()
    with patch.object(flows, 'create_markdown_artifact', publish):
        with patch.object(flows, 'create_table_artifact', AsyncMock()):
            asyncio.run(flows.attach_outputs(tmp_path))
    report = next(call.kwargs['markdown'] for call in publish.await_args_list
                  if call.kwargs['key'] == 'benchmark-report')
    assert '| plain | 7 | 3 | 1 | 1 |' in report
    assert not (tmp_path / 'REPORT.md').exists()

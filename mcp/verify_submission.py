"""Offline acceptance in a temporary copy. No serial ports or cameras are opened."""
import asyncio
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def call(root, *args, expected=0):
    result = subprocess.run([sys.executable, '-X', 'utf8', *args], cwd=root,
                            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                            text=True, encoding='utf-8', capture_output=True, timeout=90)
    if result.returncode != expected:
        raise RuntimeError(f'{args}: exit {result.returncode}\n{result.stdout}\n{result.stderr}')
    return result


async def check_mcp(root):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable,
        args=['-X', 'utf8', str(root / 'mcp_gradient.py')],
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})

    def unpack(result):
        if getattr(result, 'isError', getattr(result, 'is_error', False)):
            raise RuntimeError(str(result.content))
        return json.loads(next(c.text for c in result.content if c.type == 'text'))

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(t.name for t in (await session.list_tools()).tools)
            assert names == sorted(['gradient_get_setup', 'gradient_create_plan',
                'gradient_mock_plan', 'gradient_assess_reviews', 'gradient_classify_images'])
            setup = unpack(await session.call_tool('gradient_get_setup', {}))
            assert setup['hardware_execution'] is False
            plan = unpack(await session.call_tool('gradient_create_plan', {}))
            assert len(plan['rows']) == 10
            assert [r['edta_ml'] for r in plan['rows']] == [i / 10 for i in range(6, 16)]
            mock = unpack(await session.call_tool('gradient_mock_plan', {'plan_path': plan['plan_path']}))
            assert mock['mode'] == 'mock'
            review = unpack(await session.call_tool('gradient_assess_reviews',
                {'plan_path': plan['plan_path'], 'observations': []}))
            assert review['status'] == 'review'
    return dict(tools=names, transport='stdio', planning='passed', mock='passed',
                no_reviews_no_refinement='passed', model_inference='separate optional check')


def main():
    report = dict(hardware_opened=False, camera_opened=False,
                  scope='software only; temporary mock batch; no real operator confirmation',
                  python=sys.version.split()[0],
                  dependencies={name: importlib.metadata.version(name)
                                for name in ['fastmcp', 'mcp', 'pyserial']})
    with tempfile.TemporaryDirectory(prefix='fe-edta-submission-') as tmp:
        root = Path(tmp)
        for pattern in ['*.py', 'config*.json']:
            for source in ROOT.glob(pattern):
                shutil.copy2(source, root / source.name)
        (root / 'test_tmp').mkdir()
        tests = call(root, '-m', 'unittest', 'test_gradient', 'test_batch',
                     'test_positioning', 'test_workbuddy')
        report['unit_tests'] = tests.stderr.strip().splitlines()[-4:]
        fe = json.loads(call(root, 'batch.py', '--stage', 'fe', '--mode', 'mock',
                             '--batch', 'submission-check').stdout)
        assert fe['status'] == 'paused_for_operator'
        rejected = json.loads(call(root, 'batch.py', '--stage', 'edta', '--mode', 'mock',
                                   '--batch', 'submission-check', expected=2).stdout)
        assert rejected['status'] == 'refused'
        cfg = json.loads((root / 'config.ten_tubes.json').read_text(encoding='utf-8-sig'))
        confirmation = json.loads(call(root, 'batch.py', '--confirm-indicator',
            cfg['manual_checkpoint']['confirmation_phrase'], '--batch', 'submission-check',
            '--mode', 'mock').stdout)
        assert confirmation['status'] == 'confirmed'
        edta = json.loads(call(root, 'batch.py', '--stage', 'edta', '--batch',
                              'submission-check', '--mode', 'mock').stdout)
        assert edta['status'] == 'complete' and edta['audit']['ok']
        repeated = json.loads(call(root, 'batch.py', '--stage', 'edta', '--batch',
            'submission-check', '--mode', 'mock', expected=2).stdout)
        assert repeated['status'] == 'refused'
        state = json.loads((root / 'handoff_mock/submission-check/state.json').read_text(encoding='utf-8'))
        plans = {stage: json.loads((Path(state[f'{stage}_run']) / 'plan.json').read_text(encoding='utf-8'))
                 for stage in ['fe', 'edta']}
        report['stage_mock'] = dict(fe_status=fe['status'], before_confirmation='refused',
            edta_status=edta['status'], repeated_edta='refused',
            fe_groups=plans['fe']['aspiration_groups'], edta_groups=plans['edta']['aspiration_groups'],
            final_audit=edta['audit'])
        report['mcp'] = asyncio.run(check_mcp(root))
    model = ROOT / 'models/baseline/fe_resnet18_v2.pth'
    report['baseline_model'] = dict(included=model.is_file(),
        sha256=hashlib.sha256(model.read_bytes()).hexdigest() if model.is_file() else None)
    report['status'] = 'passed'
    dest = ROOT / 'validation/软件验证记录.json'
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

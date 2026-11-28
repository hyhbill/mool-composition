"""Check repository files and list missing submission material without hardware access."""
import ast
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
errors, pending = [], []
required = ['README.md', 'manifest.json', 'agent/.codebuddy-plugin/plugin.json',
            'agent/agents/mool-fe-edta.md', 'agent/README.md', 'mcp/requirements.txt',
            'mcp/pyproject.toml', 'mcp/.env.example', 'mcp/src/server.py', 'mcp/README.md',
            'docs/PROJECT.md', 'docs/CONFIG.md', 'NOTICE.md', 'LICENSE']
for rel in required:
    if not (ROOT / rel).is_file():
        errors.append('Missing file: ' + rel)
for path in ROOT.rglob('*.py'):
    if not any(p in path.parts for p in ['.git', '.venv', '__pycache__']):
        try:
            ast.parse(path.read_text(encoding='utf-8-sig'))
        except SyntaxError as exc:
            errors.append(f'{path.relative_to(ROOT)}: {exc}')
manifest = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
plugin = json.loads((ROOT / 'agent/.codebuddy-plugin/plugin.json').read_text(encoding='utf-8'))
for rel in plugin['agents'] + plugin['skills'] + [plugin['avatar']]:
    if not (ROOT / 'agent' / rel).exists():
        errors.append('Broken plugin reference: ' + rel)
if plugin['defaultInitPrompt'] != plugin['quickPrompts'][0]:
    errors.append('Default prompt differs from first quick prompt')
if not 40 <= len(plugin['displayDescription']['zh']) <= 50:
    errors.append('Display description length must be 40–50 characters')
for group in ['tags', 'quickPrompts']:
    if len(plugin[group]) != 3:
        errors.append(group + ' must have 3 entries')
for rel in [manifest['agent']['entry'], manifest['mcp']['entry'], manifest['cover']]:
    if not (ROOT / rel).is_file():
        errors.append('Broken manifest reference: ' + rel)
for rel in manifest.get('screenshots', []) + ([manifest['demo_video']] if manifest.get('demo_video') else []):
    if not (ROOT / rel).is_file():
        errors.append('Missing media: ' + rel)
team = manifest['team']
for field in ['name', 'organization', 'members', 'advisor']:
    if not team.get(field) or any(word in json.dumps(team[field], ensure_ascii=False)
                                  for word in ['待填写', '拟用名']):
        pending.append('Team information: ' + field)
if not manifest.get('screenshots'):
    pending.append('Real experiment screenshots have not been provided')
if not manifest.get('demo_video'):
    pending.append('Real experiment video has not been provided')
pending.extend(['Check public repository access without login',
                'Publish the final submit-v1.0 tag and chem-challenge topic',
                'Submit competition form separately'])
# Report filenames only, never print matched credential strings.
patterns = [r'sk-[A-Za-z0-9]{20,}', r'gh[pousr]_[A-Za-z0-9]{20,}',
            r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----']
for path in ROOT.rglob('*'):
    if not path.is_file() or any(p in path.parts for p in ['.git', '.venv', '__pycache__', 'dist']):
        continue
    if path.suffix not in {'.py', '.md', '.json', '.txt', '.toml', '.yaml', '.yml'}:
        continue
    text = path.read_text(encoding='utf-8-sig')
    if any(re.search(pattern, text) for pattern in patterns):
        errors.append('Possible credential in ' + str(path.relative_to(ROOT)))
model = ROOT / 'mcp/models/baseline/fe_resnet18_v2.pth'
expected = '1a5573822df6b77ff68e029e609663ea985d30989a8a01caa8cc47affe649cf7'
if not model.is_file() or hashlib.sha256(model.read_bytes()).hexdigest() != expected:
    errors.append('Baseline model missing or changed')
report = dict(structural_status='failed' if errors else 'passed', errors=errors,
              pending_submission_items=pending, hardware_accessed=False,
              note='This is not competition approval or a hardware validation.')
print(json.dumps(report, ensure_ascii=False, indent=2))
sys.exit(bool(errors))

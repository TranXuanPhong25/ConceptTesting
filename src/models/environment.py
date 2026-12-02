"""Backend configuration for benchmark processes."""
import hashlib
import os
from pathlib import Path
import shlex
import subprocess


def private_endpoint(directory, model_name):
    source = Path(os.environ.get('FINAL_ENDPOINT_ENV_FILE', '~/.config/concepttester/final-qwen.env')).expanduser()
    if not source.is_file():
        raise ValueError('Private endpoint profile is missing; configure ~/.config/concepttester/final-qwen.env')
    lines = []
    for line in source.read_text().splitlines():
        fields = shlex.split(line, comments=True)
        if fields and fields[0] == 'export':
            fields = fields[1:]
        if len(fields) == 1 and fields[0].startswith('FINAL_MODEL='):
            continue
        lines.append(line)
    lines.append('export FINAL_MODEL=' + shlex.quote(model_name))
    folder = Path.home() / '.config/concepttester/run-endpoints'
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    profile_id = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:24]
    target = folder / (profile_id + '.env')
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as output:
        output.write('\n'.join(lines) + '\n')
    return target


def load_model_environment(workspace, backend):
    if backend == 'vertex':
        keys = ('VERTEX_PROJECT', 'VERTEX_LOCATION', 'GOOGLE_CLOUD_PROJECT', 'GOOGLE_CLOUD_LOCATION',
                'LLM_THINKING_BUDGET', 'GOOGLE_APPLICATION_CREDENTIALS', 'CLOUDSDK_CONFIG')
    elif backend == 'openrouter' and not os.environ.get('OPENROUTER_API_KEY'):
        keys = ('OPENROUTER_API_KEY',)
    else:
        return
    script = '''source scripts/research_env.sh >/dev/null 2>&1 && source "scripts/${1}_env.sh" >/dev/null 2>&1 || exit 1
shift
for key in "$@"; do
    if [[ -v $key ]]; then printf '%s\\0%s\\0' "$key" "${!key}"; fi
done'''
    values = subprocess.check_output(['/bin/bash', '-c', script, 'provider-env', backend, *keys],
                                     cwd=workspace, stderr=subprocess.DEVNULL).decode().split('\0')
    os.environ.update(zip(values[:-1:2], values[1::2], strict=True))

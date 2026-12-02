"""Files shipped to isolated workers and module names used by saved runtimes."""
import os
import shutil
import sys
from pathlib import Path


def python_sources(root):
    for directory, children, files in os.walk(root / 'src'):
        package = Path(directory)
        children[:] = [
            name for name in children
            if name not in ('results', 'tests') and (package / name / '__init__.py').is_file()
        ]
        for name in files:
            if name.endswith('.py'):
                yield package / name


def copy_runtime(root, runtime, *, read_only=False):
    runtime.mkdir(parents=True, exist_ok=False)
    data = root / 'src/data'
    assets = [
        data / 'humaneval.jsonl', data / 'contracts.json', data / 'humanevalplus_v0.1.10_references.json',
        *data.glob('*LICENSE'), *(path for path in (data / 'benchmarks').glob('*') if path.is_file()),
    ]
    for source in [*python_sources(root), *assets]:
        target = runtime / source.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if read_only:
            target.chmod(0o444)


def frozen_module(runtime, module):
    package = 'src' if (Path(runtime) / 'src/__init__.py').is_file() else 'final.src'
    return f'{package}.{module}'


def enter_frozen_runtime(current_file, runtime, module, arguments):
    runtime = Path(runtime).resolve()
    if Path(current_file).resolve().is_relative_to(runtime):
        return
    module = frozen_module(runtime, module)
    if not (runtime / Path(*module.split('.')).with_suffix('.py')).is_file():
        raise FileNotFoundError(f'Missing frozen worker {module} in {runtime}')
    command = [sys.executable, '-P', '-B', '-m', module, *arguments]
    os.execve(sys.executable, command, {**os.environ, 'PYTHONPATH': str(runtime)})

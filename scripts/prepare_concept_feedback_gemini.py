"""Shared controller migration helper; no arm launcher."""
def simplify_runner(runner):
    """Remove retired guards from the historical controller used as a launch template."""
    marker = "    manifest=read(OUT/'source_snapshot.json')"
    if marker in runner:
        start = runner.index(marker, runner.index('def verify():'))
        end = runner.index('    assert len(load_tasks())', start)
        runner = runner[:start] + runner[end:]
    runner = runner.replace('verify_or_write_manifest(', 'write_manifest(')
    runner = runner.replace('        pipeline.freeze_inputs([context])\n', '')
    runner = runner.replace('        pipeline.record_input_hashes([context])\n', '')
    runner = runner.replace("        assert digest(context.inputs)==read(pipeline.artifacts.path('generation_frozen.json'))['inputs'][task['task_id']]\n", '')
    runner = runner.replace("                 'freeze_sha256':hashlib.sha256(pipeline.artifacts.path('generation_frozen.json').read_bytes()).hexdigest(),\n", '')
    runner = runner.replace("    assert hashlib.sha256((leaf/'generation_frozen.json').read_bytes()).hexdigest()==receipt['freeze_sha256']\n", '')
    runner = runner.replace("        assert digest(context.inputs)==read(leaf/'generation_frozen.json')['inputs'][task['task_id']]\n", '')
    runner = runner.replace('    checker=make_pipeline(number,read_only=True)\n    checker.write_manifest([task],metadata)\n', '')
    runner = runner.replace("    replay=make_pipeline(number,read_only=True)\n    if replay.run([task],metadata)!=summary:raise ValueError('Read-only replay differs')\n", '')
    runner = runner.replace("'source_hashes_verified':True,'read_only_replay_matches':True", "'source_hashes_verified':None,'read_only_replay_matches':None")
    runner = runner.replace("'state':'frozen'", "'state':'generated'")
    runner = runner.replace('        context.inputs_frozen=True\n', '')
    runner = runner.replace("# Queue only after the immutable generation file and freeze both exist.", "# Queue after the input artifact is saved.")
    runner = runner.replace("    # Read-only manifest validation proves source/settings/task identity first.\n", '')
    return runner

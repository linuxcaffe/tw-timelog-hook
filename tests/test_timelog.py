"""The on-modify hook, run as Taskwarrior runs it, in a throwaway HOME."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / 'on-modify_timelog.py'
TASK = {'description': 'paint "start": é', 'entry': '20261201T100000Z', 'project': 'home.shed',
        'status': 'pending', 'tags': ['start'], 'uuid': '11111111-1111-4111-8111-111111111111'}


def ago(minutes):
    return (datetime.utcnow() - timedelta(minutes=minutes)).strftime('%Y%m%dT%H%M%SZ')


def note(text):
    return {'annotations': [{'entry': ago(0), 'description': text}]}


@pytest.fixture
def run(tmp_path):
    def go(old, new):
        env = {**os.environ, 'HOME': str(tmp_path), 'USERPROFILE': str(tmp_path)}
        r = subprocess.run([sys.executable, str(HOOK)], input=f'{json.dumps(old)}\n{json.dumps(new)}\n',
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        return json.loads(lines[-1] if lines[-1].startswith('{') else lines[0]), r.stdout
    go.log = tmp_path / '.task' / 'time' / 'tw.timeclock'
    return go


def test_an_edit_passes_through_unlogged(run):
    new = {**TASK, 'priority': '2'}
    assert run(TASK, new)[0] == new
    assert run({**TASK, 'start': ago(5)}, {**new, 'start': ago(5)})[0]['priority'] == '2'
    assert not run.log.exists()


def test_a_stop_is_logged(run):
    assert run({**TASK, 'start': ago(30)}, TASK)[0] == TASK
    first, second = run.log.read_text(encoding='utf-8').splitlines()[:2]
    assert first.startswith('i ') and second.startswith('o ')
    assert f"home:shed  * (0) {TASK['description']}  ;" in first


@pytest.mark.parametrize('status, prefix', [
    ('pending', '* (2) '),
    ('completed', '! (2) '),
    ('deleted', ''),
])
def test_stop_uses_final_status_and_annotation_count(run, status, prefix):
    old = {**TASK, 'start': ago(30)}
    new = {**TASK, 'status': status, 'annotations': [
        {'entry': ago(20), 'description': 'first note'},
        {'entry': ago(10), 'description': 'second note'},
    ]}
    assert run(old, new)[0] == new
    first = run.log.read_text(encoding='utf-8').splitlines()[0]
    assert first.endswith(f"home:shed  {prefix}{TASK['description']}  ; start:, uuid:{TASK['uuid']}")


@pytest.mark.parametrize('tags, expected', [
    ([], ''),
    (['home'], 'home:, '),
    (['home', 'outside'], 'home:, outside:, '),
])
def test_each_tag_is_a_separate_timeclock_field(run, tags, expected):
    task = {**TASK, 'tags': tags}
    assert run({**task, 'start': ago(10)}, task)[0] == task
    first = run.log.read_text().splitlines()[0]
    assert first.endswith(f"; {expected}uuid:{task['uuid']}")


def test_a_start_can_be_backdated(run):
    """2.2.2: timedelta was used but not imported, so this crashed."""
    out, said = run(TASK, {**TASK, 'start': ago(0), **note('15')})
    assert abs(datetime.strptime(out['start'], '%Y%m%dT%H%M%SZ') - (datetime.utcnow() - timedelta(minutes=15))) < timedelta(seconds=20)
    assert 'annotations' not in out and '15m ago' in said


def test_a_stop_can_be_backdated(run):
    out, said = run({**TASK, 'start': ago(60)}, {**TASK, **note('20')})
    assert 'annotations' not in out and '20m ago' in said
    lines = run.log.read_text(encoding='utf-8').splitlines()
    assert 'home:shed  * (0) ' in lines[0]
    i, o = [datetime.strptime(' '.join(l.split()[1:3]), '%Y/%m/%d %H:%M:%S') for l in lines[:2]]
    assert timedelta(minutes=39) <= o - i <= timedelta(minutes=41)

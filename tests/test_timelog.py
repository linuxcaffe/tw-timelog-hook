"""The on-modify hook, run as Taskwarrior runs it, in a throwaway HOME."""
import json
import os
import re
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
        r = subprocess.run([sys.executable, str(HOOK)], input=f'{json.dumps(old)}\n{json.dumps(new)}\n',
                           capture_output=True, text=True, env={**os.environ, 'HOME': str(tmp_path)})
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


def without_annotations(task):
    return {k: v for k, v in task.items() if k != 'annotations'}


def test_a_stop_is_logged(run):
    out, _ = run({**TASK, 'start': ago(30)}, TASK)
    assert without_annotations(out) == TASK
    first, second = run.log.read_text().splitlines()[:2]
    assert first.startswith('i ') and 'home:shed' in first and second.startswith('o ')


@pytest.mark.parametrize('tags, expected', [
    ([], ''),
    (['home'], 'home:, '),
    (['home', 'outside'], 'home:, outside:, '),
])
def test_each_tag_is_a_separate_timeclock_field(run, tags, expected):
    task = {**TASK, 'tags': tags}
    out, _ = run({**task, 'start': ago(10)}, task)
    assert without_annotations(out) == task
    first = run.log.read_text().splitlines()[0]
    assert first.endswith(f"; {expected}uuid:{task['uuid']}")


def test_a_start_can_be_backdated(run):
    """2.2.2: timedelta was used but not imported, so this crashed."""
    out, said = run(TASK, {**TASK, 'start': ago(0), **note('15')})
    assert abs(datetime.strptime(out['start'], '%Y%m%dT%H%M%SZ') - (datetime.utcnow() - timedelta(minutes=15))) < timedelta(seconds=20)
    assert 'annotations' not in out and '15m ago' in said


def test_a_stop_can_be_backdated(run):
    out, said = run({**TASK, 'start': ago(60)}, {**TASK, **note('20')})
    assert '20m ago' in said
    annos = out.get('annotations', [])
    assert len(annos) == 1
    assert annos[0]['description'] == f'timelog: (duration: 40m) {run.log}'
    i, o = [datetime.strptime(' '.join(l.split()[1:3]), '%Y/%m/%d %H:%M:%S') for l in run.log.read_text().splitlines()[:2]]
    assert timedelta(minutes=39) <= o - i <= timedelta(minutes=41)


@pytest.mark.parametrize('minutes, expected', [
    (35, '35m'),
    (95, '1h 35m'),
    (120, '2h'),
])
def test_stop_annotates_task_with_duration_and_file(run, minutes, expected):
    out, _ = run({**TASK, 'start': ago(minutes)}, TASK)
    annos = out.get('annotations', [])
    assert len(annos) == 1
    assert annos[0]['description'] == f'timelog: (duration: {expected}) {run.log}'
    entry_utc = datetime.strptime(annos[0]['entry'], '%Y%m%dT%H%M%SZ')
    assert abs(datetime.utcnow() - entry_utc) < timedelta(seconds=10)


def test_stop_annotates_subminute_duration_in_seconds(run):
    start_30s = (datetime.utcnow() - timedelta(seconds=30)).strftime('%Y%m%dT%H%M%SZ')
    out, _ = run({**TASK, 'start': start_30s}, TASK)
    annos = out.get('annotations', [])
    assert len(annos) == 1
    assert re.fullmatch(rf'timelog: \(duration: (?:3[0-5])s\) {re.escape(str(run.log))}', annos[0]['description'])


def test_stop_preserves_existing_annotations(run):
    existing = note('existing user note')
    out, _ = run({**TASK, **existing, 'start': ago(15)}, {**TASK, **existing})
    descs = [a['description'] for a in out['annotations']]
    assert descs == ['existing user note', f'timelog: (duration: 15m) {run.log}']


def test_stop_annotation_entry_matches_backdated_timeclock_out(run):
    out, _ = run({**TASK, 'start': ago(60)}, {**TASK, **note('20')})
    o_line = [l for l in run.log.read_text().splitlines() if l.startswith('o ')][0]
    o_local = datetime.strptime(' '.join(o_line.split()[1:3]), '%Y/%m/%d %H:%M:%S')
    entry_utc = datetime.strptime(out['annotations'][0]['entry'], '%Y%m%dT%H%M%SZ')
    entry_local = datetime.fromtimestamp((entry_utc - datetime(1970, 1, 1)).total_seconds())
    assert entry_local == o_local


def test_paused_open_session_annotates_task(run):
    run.log.parent.mkdir(parents=True, exist_ok=True)
    open_start = (datetime.now() - timedelta(minutes=60)).strftime('%Y/%m/%d %H:%M:%S')
    run.log.write_text(f'i {open_start} misc:work  manual session\n', encoding='utf-8')
    out, _ = run({**TASK, 'start': ago(30)}, TASK)
    assert out['annotations'][-1]['description'] == f'timelog: (duration: 30m) {run.log}'


def test_overlapping_open_session_does_not_annotate(run):
    run.log.parent.mkdir(parents=True, exist_ok=True)
    open_start = (datetime.now() - timedelta(minutes=5)).strftime('%Y/%m/%d %H:%M:%S')
    run.log.write_text(f'i {open_start} misc:work  manual session\n', encoding='utf-8')
    out, _ = run({**TASK, 'start': ago(30)}, TASK)
    assert 'annotations' not in out

"""Operator decisions. Approval files are bound to one run and question."""
import json
import time
from pathlib import Path
from uuid import uuid4


def cli_ask(question, options=None):
    print(f'\n[agent asks] {question}')
    if options:
        print('  options: ' + ' / '.join(options))
    return input('> ').strip()


def write_json(path, data):
    tmp = path.with_name(uuid4().hex + '.tmp')
    tmp.write_text(json.dumps(data), encoding='utf-8')
    tmp.replace(path)


def file_ask(run_dir, poll=0.5, timeout=1800):
    q_path = Path(run_dir) / 'question.json'
    a_path = Path(run_dir) / 'answer.json'

    def ask(question, options=None, request=None):
        metadata = request or dict(question_id=uuid4().hex, run_id=Path(run_dir).name)
        deadline = min(time.time() + timeout, metadata.get('expires_at', float('inf')))
        write_json(q_path, dict(question=question, options=options, **metadata))
        try:
            while time.time() < deadline:
                if a_path.exists():
                    try:
                        reply = json.loads(a_path.read_text(encoding='utf-8'))
                    except (ValueError, OSError):
                        time.sleep(poll)
                        continue
                    a_path.unlink(missing_ok=True)
                    if (isinstance(reply, dict) and reply.get('question_id') == metadata['question_id']
                            and reply.get('run_id') == metadata['run_id'] and isinstance(reply.get('answer'), str)
                            and (not options or reply['answer'] in options)):
                        return reply['answer']
                time.sleep(poll)
            return 'deny' if request else ''
        finally:
            q_path.unlink(missing_ok=True)
    ask.request = ask
    return ask


def scripted_ask(answers, default='deny', expected=None):
    """Clarifications use text matching. Approvals require an exact fixture."""
    def ask(question, options=None, request=None):
        if request:
            return 'approve' if expected and request['arguments'] == expected else 'deny'
        for key, val in (answers or {}).items():
            if key.lower() in question.lower():
                return val
        return default
    ask.request = ask
    return ask

"""Run live tests against an isolated, temporary MySQL instance and loopback services."""
import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import httpx
import mysql.connector

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_for(probe, proc, label):
    for _ in range(120):
        if proc.poll() is not None:
            raise RuntimeError(f'{label} exited early. See service logs.')
        try:
            if probe():
                return
        except (httpx.HTTPError, mysql.connector.Error) as error:
            if _ == 5:
                print(label, str(error)[:180], flush=True)
            if isinstance(error, mysql.connector.Error) and error.errno == 1045:
                raise
        time.sleep(0.5)
    raise TimeoutError(f'{label} did not start')


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysqld', default=shutil.which('mysqld') or
                        r'C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqld.exe')
    parser.add_argument('--smoke', action='store_true', help='Only run T1')
    args = parser.parse_args()
    if not Path(args.mysqld).is_file():
        parser.error('Provide --mysqld with the path to MySQL Server 8.')
    os.chdir(ROOT)
    output = ROOT / 'runs' / ('validation-' + secrets.token_hex(5))
    output.mkdir(parents=True)
    print(f'Validation artifacts: {output}', flush=True)
    with tempfile.TemporaryDirectory(prefix='autoflow-test-') as tmp, ExitStack() as stack:
        work = Path(tmp)
        db_port, vp, fd, browser = [port() for _ in range(4)]
        env = dict(os.environ, DB_HOST='127.0.0.1', DB_PORT=str(db_port), DB_NAME='autoflow_test',
                   DB_USER='root', DB_PASSWORD=secrets.token_hex(16),
                   VERIFIER_DB_USER='autoflow_verifier', VERIFIER_DB_PASSWORD=secrets.token_hex(16),
                   AUTOFLOW_TEST_TOKEN=secrets.token_hex(24), VENDOR_USER='test@example.test',
                   VENDOR_PASSWORD=secrets.token_hex(12), FINANCEDESK_USER='test-clerk',
                   FINANCEDESK_PASSWORD=secrets.token_hex(12), FAULTS='', VENDOR_DATA_DIR=str(work / 'portal'),
                   VENDOR_URL=f'http://127.0.0.1:{vp}', FINANCEDESK_URL=f'http://127.0.0.1:{fd}',
                   BROWSER_URL=f'http://127.0.0.1:{browser}', PORT=str(browser), EVAL_OUTPUT_DIR=str(output),
                   PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1', NO_PROXY='localhost,127.0.0.1')
        def run(*command):
            subprocess.run(command, env=env, check=True)

        def start(label, *command):
            log = stack.enter_context((output / (label + '.log')).open('wb'))
            proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
            stack.callback(stop, proc)
            return proc

        bootstrap = work / 'bootstrap.sql'
        bootstrap.write_text("ALTER USER 'root'@'localhost' IDENTIFIED BY '%s';\n" % env['DB_PASSWORD'])
        server_args = [args.mysqld, '--no-defaults', f'--datadir={work / "db"}', '--console']
        if os.name == 'nt':
            server_args.append('--no-monitor')
        run(*server_args, '--initialize-insecure')
        db = start('mysql', *server_args, '--bind-address=127.0.0.1', '--mysqlx=OFF',
                   '--secure-file-priv=NULL', f'--port={db_port}', f'--init-file={bootstrap}')
        def connect():
            return mysql.connector.connect(user='root', password=env['DB_PASSWORD'],
                                           host='127.0.0.1', port=db_port, connection_timeout=2)

        def ready():
            with connect():
                return True

        wait_for(ready, db, 'mysql')
        bootstrap.unlink()

        def shutdown():
            if db.poll() is None:
                with connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute('SHUTDOWN')
                db.wait(timeout=15)
        stack.callback(shutdown)
        run(PYTHON, '-c', 'from env import db,seed; from pathlib import Path; import os; '
            'seed.DATA=Path(os.environ["VENDOR_DATA_DIR"]); seed.PDFS=seed.DATA/"pdfs"; '
            'seed.seed_files(); db.init_schema()')
        with connect() as conn, conn.cursor() as cur:
            cur.execute("CREATE USER 'autoflow_verifier'@'localhost' IDENTIFIED BY %s",
                        (env['VERIFIER_DB_PASSWORD'],))
            for table in ('payables', 'purchase_requests'):
                cur.execute(f"GRANT SELECT ON autoflow_test.{table} TO 'autoflow_verifier'@'localhost'")
        services = [
            ('vendor', vp, [PYTHON, '-m', 'uvicorn', 'env.vendor_portal.app:app', '--port', str(vp)]),
            ('finance', fd, [PYTHON, '-m', 'uvicorn', 'env.financedesk.app:app', '--port', str(fd)]),
            ('browser', browser, ['node', 'browser/server.js']),
        ]
        for name, number, cmd in services:
            proc = start(name, *cmd)
            url = f'http://127.0.0.1:{number}/health'
            wait_for(lambda: httpx.get(url, timeout=2, trust_env=False).is_success, proc, name)
        if not args.smoke:
            run(PYTHON, '-m', 'pytest', '-q', 'tests/test_integration.py', '-p', 'no:cacheprovider',
                '--basetemp', str(work / 'pytest'), '--tb=short')
        run(PYTHON, '-m', 'evals.run_evals', '--mock', *(['--only', 'T1_happy'] if args.smoke else []))


if __name__ == '__main__':
    main()

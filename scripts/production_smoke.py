import gzip
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

project = Path(__file__).resolve().parent.parent
python = project / '.venv/bin/python'
with TemporaryDirectory(prefix='jobcrm-production-smoke-') as directory:
    root = Path(directory)
    environment = {**os.environ, 'DJANGO_SETTINGS_MODULE':'config.settings', 'DEBUG':'False', 'SECRET_KEY':secrets.token_urlsafe(64), 'ALLOWED_HOSTS':'localhost,127.0.0.1', 'CSRF_TRUSTED_ORIGINS':'https://localhost', 'DB_ENGINE':'sqlite', 'SQLITE_PATH':str(root/'db.sqlite3'), 'MEDIA_ROOT':str(root/'media'), 'STATIC_ROOT':str(root/'staticfiles'), 'TRUST_PROXY_HEADERS':'True', 'SECURE_SSL_REDIRECT':'True', 'SESSION_COOKIE_SECURE':'True', 'CSRF_COOKIE_SECURE':'True', 'LOG_LEVEL':'ERROR'}
    def manage(*args):
        result = subprocess.run([str(python),'manage.py',*args],cwd=project,env=environment,capture_output=True,text=True,timeout=60)
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result
    manage('migrate','--noinput')
    print('Isolated production migrations: PASS', flush=True)
    result = manage('check','--deploy')
    print('Production check --deploy:', result.stderr.strip() or result.stdout.strip(), flush=True)
    manage('collectstatic','--noinput')
    print('Production collectstatic: PASS', flush=True)
    seed = subprocess.run([str(python), '-c', """
import django, json
django.setup()
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import Client
from jobs.models import JobOpportunity, JobDocument
user = get_user_model().objects.create_user('isolated-production-smoke')
job = JobOpportunity.objects.create(workspace=user.memberships.get().workspace, title='Persistent synthetic job')
doc = JobDocument.objects.create(workspace=job.workspace, job=job, uploaded_by=user, document_type='resume', original_filename='resume.pdf', file=ContentFile(b'%PDF-1.7\\n%%EOF', name='resume.pdf'))
client = Client()
client.force_login(user)
print(json.dumps({'job': str(job.pk), 'document': str(doc.pk), 'cookie': client.cookies['sessionid'].value}))
"""], env=environment, cwd=project, capture_output=True, text=True, timeout=30)
    if seed.returncode: raise RuntimeError(seed.stderr)
    import json
    seeded = json.loads(seed.stdout.strip())
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    environment['GUNICORN_BIND']=f'127.0.0.1:{port}'
    with (root/'gunicorn.log').open('w+') as log:
        process=subprocess.Popen([str(project/'.venv/bin/gunicorn'),'--config','gunicorn.conf.py','config.wsgi:application'],cwd=project,env=environment,stdout=log,stderr=log)
        try:
            base=f'http://127.0.0.1:{port}'
            for attempt in range(50):
                try:
                    with urlopen(base+'/health/', timeout=2) as response:
                        assert response.status==200 and response.read()==b'ok\n'
                    break
                except Exception:
                    if process.poll() is not None:
                        log.seek(0); raise RuntimeError(log.read())
                    time.sleep(.1)
            else: raise RuntimeError('Gunicorn health timeout')
            print('Gunicorn startup and anonymous HTTP health: PASS',flush=True)
            headers={'X-Forwarded-Proto':'https','Accept-Encoding':'gzip'}
            with urlopen(Request(base+'/login/',headers=headers)) as response:
                assert response.status==200
                assert 'Secure' in response.headers.get('Set-Cookie','')
            for asset in ['vendor/bootstrap/bootstrap.min.css','vendor/htmx/htmx.min.js','css/app.css','js/document-upload.js','js/relationship-form.js','admin/css/base.css']:
                with urlopen(Request(base+'/static/'+asset,headers=headers)) as response:
                    assert response.status==200
                    body=response.read()
                    if response.headers.get('Content-Encoding')=='gzip': body=gzip.decompress(body)
                    assert body
            print('DEBUG=False login and six collected static assets: PASS',flush=True)
            try:
                urlopen(Request(base+'/media/private.pdf',headers=headers))
            except HTTPError as error:
                assert error.code==404
            else: raise AssertionError('Media publicly served')
            print('No public media route: PASS',flush=True)
            authorized = {**headers, 'Cookie': 'sessionid=' + seeded['cookie']}
            for suffix, disposition in [('view', 'inline'), ('download', 'attachment')]:
                with urlopen(Request(base+'/documents/'+seeded['document']+'/'+suffix+'/', headers=authorized)) as response:
                    assert response.headers['Content-Disposition'].startswith(disposition)
                    assert b'%PDF-' in response.read()
            with urlopen(Request(base+'/jobs/'+seeded['job']+'/', headers=authorized)) as response:
                assert b'Persistent synthetic job' in response.read()
            print('Authorized PDF inline/download and persistent record: PASS', flush=True)
        finally:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=40)
        assert process.returncode==0
        print('Graceful SIGTERM shutdown: PASS',flush=True)

    # Reuse exactly the same isolated database/media across process replacement.
    for mode in ('gunicorn-restart', 'native-runserver'):
        runtime_env = {**environment}
        if mode == 'native-runserver':
            runtime_env.update(DEBUG='True', SECURE_SSL_REDIRECT='False', SESSION_COOKIE_SECURE='False', CSRF_COOKIE_SECURE='False')
            command = [str(python), 'manage.py', 'runserver', f'127.0.0.1:{port}', '--noreload']
        else:
            command = [str(project/'.venv/bin/gunicorn'), '--config', 'gunicorn.conf.py', 'config.wsgi:application']
        with (root/(mode+'.log')).open('w+') as log:
            process = subprocess.Popen(command, cwd=project, env=runtime_env, stdout=log, stderr=log)
            try:
                for attempt in range(50):
                    try:
                        with urlopen(base+'/health/', timeout=2) as response:
                            assert response.status == 200
                        break
                    except Exception:
                        if process.poll() is not None:
                            log.seek(0); raise RuntimeError(log.read())
                        time.sleep(.1)
                else: raise RuntimeError('Restart health timeout')
                authorized = {'X-Forwarded-Proto': 'https', 'Cookie': 'sessionid='+seeded['cookie']}
                with urlopen(Request(base+'/jobs/'+seeded['job']+'/', headers=authorized)) as response:
                    assert b'Persistent synthetic job' in response.read()
                with urlopen(Request(base+'/documents/'+seeded['document']+'/download/', headers=authorized)) as response:
                    assert response.headers['Content-Disposition'].startswith('attachment')
                    assert response.read().startswith(b'%PDF-')
                print(mode + ' database/media persistence: PASS', flush=True)
            finally:
                process.send_signal(signal.SIGINT if mode == 'native-runserver' else signal.SIGTERM)
                process.wait(timeout=40)

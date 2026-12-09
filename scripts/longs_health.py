#!/usr/bin/env python3
"""Cloud Shell health check for Longs: settings, keys record, voices, permissions, errors. Read-only except
that it copies the Films "saved keys" record (which keys were saved, when, last 4 characters) into Longs
if Longs has none, so Administrator shows the same key status on both studios."""
import json
import subprocess
import sys
import urllib.error
import urllib.request

PROJECT, REGION = 'badmad-dangerous', 'europe-west1'


def run(*args, check=True):
    r = subprocess.run(args, capture_output=True, text=True)
    if check and r.returncode:
        sys.exit(r.stderr.strip())
    return r.stdout


def settings(secret):
    return json.loads(run('gcloud', 'secrets', 'versions', 'access', 'latest', '--secret', secret, '--project', PROJECT))


def call(method, url, token, body=None):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        sys.exit(f'{method} {url.rsplit("/", 3)[-3:]} failed: {e.code}')


films, longs = settings('byron-service-bootstrap'), settings('byron-longs-bootstrap')
fc, lc = films['config'], longs['config']
print('1. Settings')
print('   Longs address  ', lc['identity']['origin'], '| frame', longs['processing_plan']['output'])
print('   Same accounts  ', lc['identity']['admin_subjects'] == fc['identity']['admin_subjects'])
print('   Same key secrets', lc['secret_resources'] == fc['secret_resources'])
print('   Same voice/model', lc.get('lean_generation') == fc.get('lean_generation'))
print('   Per-film limit  $%d (Films $%d)' % (lc['budget']['job_cap_cents'] // 100, fc['budget']['job_cap_cents'] // 100))

token = run('gcloud', 'auth', 'print-access-token').strip()
base = f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/{fc['firestore']['database']}/documents/byron_control"
F, L = fc['firestore']['namespace'], lc['firestore']['namespace']
print('2. Studio records')
voices = call('GET', f'{base}/{L}/voices/library', token)
names = [v['mapValue']['fields']['name']['stringValue'] for v in (voices or {}).get('fields', {}).get('voices', {}).get('arrayValue', {}).get('values', [])]
print('   Longs voices   ', ', '.join(names) or 'NONE')
keys_f = call('GET', f'{base}/{F}/settings/saved_keys', token)
keys_l = call('GET', f'{base}/{L}/settings/saved_keys', token)
if keys_f and not keys_l:
    call('PATCH', f'{base}/{L}/settings/saved_keys', token, {'fields': keys_f['fields']})
    keys_l = call('GET', f'{base}/{L}/settings/saved_keys', token)
    print('   Saved-keys record copied from Films')
print('   Longs saved keys', ', '.join(sorted((keys_l or {}).get('fields', {}))) or 'none')

print('3. Permissions')
for name in sorted(set(lc['secret_resources'].values())):
    members = run('gcloud', 'secrets', 'get-iam-policy', name.rsplit('/', 1)[1], '--project', PROJECT, '--format', 'value(bindings.members)')
    state = run('gcloud', 'secrets', 'versions', 'list', name.rsplit('/', 1)[1], '--project', PROJECT, '--limit', '1', '--format', 'value(state)').strip()
    print(f"   {name.rsplit('/', 1)[1]:22} {state:8} website:{'byron-studio-service' in members} film-maker:{'byron-studio-worker' in members}")
job_iam = run('gcloud', 'run', 'jobs', 'get-iam-policy', 'byron-renderer-longs', '--region', REGION, '--project', PROJECT, '--format', 'json')
print('   Website may start the Longs film maker:', 'byron-studio-service' in job_iam and 'jobsExecutorWithOverrides' in job_iam)

print('4. Errors in the last 2 days (Longs website and film maker)')
for kind, name in (('cloud_run_revision', 'service_name="byron-longs"'), ('cloud_run_job', 'job_name="byron-renderer-longs"')):
    rows = run('gcloud', 'logging', 'read', f'resource.type="{kind}" AND resource.labels.{name} AND severity>=ERROR',
               '--freshness', '2d', '--limit', '5', '--project', PROJECT, '--format', 'value(timestamp,textPayload)', check=False)
    print(f'   {kind:20}', 'none' if not rows.strip() else '\n' + rows[:1500])
execs = run('gcloud', 'run', 'jobs', 'executions', 'list', '--job', 'byron-renderer-longs', '--region', REGION, '--project', PROJECT,
            '--format', 'value(name,status.succeededCount,status.failedCount)', check=False).strip()
print('5. Longs films made so far:', execs or 'none yet')

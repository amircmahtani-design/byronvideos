#!/usr/bin/env python3
"""Create the Longs studio (longs.badmaddangerous.com) next to Films, in Google Cloud Shell.

Run it in Cloud Shell (console.cloud.google.com, the >_ button), from a copy of this repository,
with the Longs settings file made by `scripts/renew_owner_setup.py --longs` (see hosted/LONGS.md):

    python3 scripts/setup_longs_cloud.py --settings longs-settings.json --image <new image digest>

It copies the Films website (Cloud Run service byron-studio) and film maker (Cloud Run job
byron-renderer) into byron-longs and byron-renderer-longs, changing only three things:
the settings secret (byron-longs-bootstrap, version 1), the image and the names. The owner key
fingerprint, service accounts, CPU/memory and timeouts stay exactly as on Films. Films is
read, never changed. Every step prints what it does; rerunning is safe (existing pieces are kept
or updated, never deleted).
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT, REGION = 'badmad-dangerous', 'europe-west1'
FILMS_SERVICE, FILMS_JOB, FILMS_SECRET = 'byron-studio', 'byron-renderer', 'byron-service-bootstrap'
LONGS_SERVICE, LONGS_JOB, LONGS_SECRET = 'byron-longs', 'byron-renderer-longs', 'byron-longs-bootstrap'
DOMAIN = 'longs.badmaddangerous.com'
IMAGE = re.compile(r'europe-west1-docker\.pkg\.dev/badmad-dangerous/[a-z0-9-]+/[a-z0-9-]+@sha256:[0-9a-f]{64}')


def gcloud(*args, check=True, capture=True):
    command = ['gcloud', *args, '--project', PROJECT]
    print('  $ ' + ' '.join(command))
    result = subprocess.run(command, text=True, capture_output=capture)
    if check and result.returncode != 0:
        sys.exit(f'Stopped: that step failed.\n{result.stderr.strip()}')
    return result


def export(kind, name):
    return json.loads(gcloud('run', kind, 'describe', name, '--region', REGION, '--format', 'json').stdout)


def retarget(resource, name, image):
    """Same definition, new name, new image, Longs settings secret. Everything else untouched."""
    found = {'image': 0, 'secret': 0}

    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get('image'), str) and 'docker.pkg.dev' in value['image']:
                value['image'] = image; found['image'] += 1
            ref = value.get('secretKeyRef')
            if isinstance(ref, dict) and ref.get('name') == FILMS_SECRET:
                ref['name'], ref['key'] = LONGS_SECRET, '1'; found['secret'] += 1
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(resource)
    if found['image'] == 0 or found['secret'] == 0:
        sys.exit(f'Stopped: could not find the image and settings secret in {name}; nothing was created.')
    meta = resource['metadata']
    for key in ('uid', 'resourceVersion', 'generation', 'creationTimestamp', 'selfLink'):
        meta.pop(key, None)
    meta['name'] = name
    meta['annotations'] = {k: v for k, v in (meta.get('annotations') or {}).items()
                           if not k.startswith(('serving.knative.dev/', 'run.googleapis.com/operation-id',
                                                'run.googleapis.com/creator', 'run.googleapis.com/lastModifier',
                                                'run.googleapis.com/ingress-status', 'run.googleapis.com/urls'))}
    template_meta = resource.get('spec', {}).get('template', {}).get('metadata', {})
    template_meta.pop('name', None)  # Cloud Run names the first revision itself.
    resource.pop('status', None)
    return resource


def replace(kind, resource):
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as handle:
        json.dump(resource, handle)
    gcloud('run', kind, 'replace', handle.name, '--region', REGION)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--settings', required=True, type=Path, help='Longs settings from renew_owner_setup.py --longs')
    parser.add_argument('--image', required=True, help='The new build image (…@sha256:…), the one with Longs in it')
    args = parser.parse_args()
    if not IMAGE.fullmatch(args.image):
        sys.exit('Use the full digest-pinned image: europe-west1-docker.pkg.dev/badmad-dangerous/…@sha256:…')
    settings = json.loads(args.settings.read_text(encoding='utf-8-sig'))
    if settings['config']['identity']['origin'] != 'https://' + DOMAIN or settings['processing_plan']['output']['width'] != 1920:
        sys.exit('These are not the Longs settings. Make them with renew_owner_setup.py --longs first.')

    print('1. Reading Films (nothing is changed there)')
    service, job = export('services', FILMS_SERVICE), export('jobs', FILMS_JOB)

    print('2. Settings secret byron-longs-bootstrap')
    exists = gcloud('secrets', 'describe', LONGS_SECRET, check=False).returncode == 0
    if exists:
        print('   It already exists; keeping it. (Add a new version by hand if you made new settings.)')
    else:
        policy = json.loads(gcloud('secrets', 'describe', FILMS_SECRET, '--format', 'json').stdout).get('replication', {})
        where = (['--replication-policy', 'user-managed', '--locations',
                  ','.join(r['location'] for r in policy['userManaged']['replicas'])]
                 if 'userManaged' in policy else ['--replication-policy', 'automatic'])
        gcloud('secrets', 'create', LONGS_SECRET, '--data-file', str(args.settings), *where)
    accounts = {x for x in (service['spec']['template']['spec'].get('serviceAccountName'),
                            job['spec']['template']['spec']['template']['spec'].get('serviceAccountName')) if x}
    for account in sorted(accounts):
        gcloud('secrets', 'add-iam-policy-binding', LONGS_SECRET, '--member', 'serviceAccount:' + account,
               '--role', 'roles/secretmanager.secretAccessor')

    print('3. Film maker byron-renderer-longs (copy of byron-renderer)')
    replace('jobs', retarget(job, LONGS_JOB, args.image))
    policy = json.loads(gcloud('run', 'jobs', 'get-iam-policy', FILMS_JOB, '--region', REGION, '--format', 'json').stdout)
    for binding in policy.get('bindings', []):
        for member in binding['members']:
            gcloud('run', 'jobs', 'add-iam-policy-binding', LONGS_JOB, '--region', REGION, '--member', member, '--role', binding['role'])

    print('4. Website byron-longs (copy of byron-studio)')
    replace('services', retarget(service, LONGS_SERVICE, args.image))
    policy = json.loads(gcloud('run', 'services', 'get-iam-policy', FILMS_SERVICE, '--region', REGION, '--format', 'json').stdout)
    for binding in policy.get('bindings', []):
        for member in binding['members']:
            gcloud('run', 'services', 'add-iam-policy-binding', LONGS_SERVICE, '--region', REGION, '--member', member, '--role', binding['role'])
    ready = export('services', LONGS_SERVICE)
    conditions = {c['type']: c['status'] for c in ready.get('status', {}).get('conditions', [])}
    print(f"   Website Ready: {conditions.get('Ready', 'unknown')}  ({ready.get('status', {}).get('url', '')})")

    print('5. Web address longs.badmaddangerous.com')
    mapped = gcloud('beta', 'run', 'domain-mappings', 'describe', '--domain', DOMAIN, '--region', REGION, check=False)
    if mapped.returncode != 0:
        gcloud('beta', 'run', 'domain-mappings', 'create', '--service', LONGS_SERVICE, '--domain', DOMAIN, '--region', REGION)
    records = gcloud('beta', 'run', 'domain-mappings', 'describe', '--domain', DOMAIN, '--region', REGION, '--format',
                     'value(status.resourceRecords)')
    print('   DNS record for longs (add it where badmaddangerous.com DNS lives, if not there yet):')
    print('   ' + records.stdout.strip())

    print('\nDone. Next: add the sign-in address to Google (hosted/LONGS.md step 5), then open https://' + DOMAIN)


if __name__ == '__main__':
    main()

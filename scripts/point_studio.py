#!/usr/bin/env python3
"""Point one studio (website + film maker) at a build, a settings version and an owner key. Cloud Shell.

hosted/RELEASING.md steps 6-8 without hand-editing YAML: the website first (waits until the new
revision is Ready and serving), then the film maker, then prints both so you can see they match.

    python3 scripts/point_studio.py --studio films --image <…@sha256:…> --settings-version 27 --pin <fingerprint>
    python3 scripts/point_studio.py --studio longs --image <…@sha256:…> --settings-version 1 --pin <fingerprint>

Only those three values change; everything else in each definition is kept as it is.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time

PROJECT, REGION = 'badmad-dangerous', 'europe-west1'
STUDIOS = {'films': ('byron-studio', 'byron-renderer', 'byron-service-bootstrap'),
           'longs': ('byron-longs', 'byron-renderer-longs', 'byron-longs-bootstrap')}
IMAGE = re.compile(r'europe-west1-docker\.pkg\.dev/badmad-dangerous/[a-z0-9-]+/[a-z0-9-]+@sha256:[0-9a-f]{64}')


def gcloud(*args):
    command = ['gcloud', *args, '--project', PROJECT]
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode != 0:
        sys.exit(f'Stopped at: {" ".join(command)}\n{result.stderr.strip()}')
    return result.stdout


def describe(kind, name):
    return json.loads(gcloud('run', kind, 'describe', name, '--region', REGION, '--format', 'json'))


def container_spec(kind, resource):
    spec = resource['spec']['template']['spec']
    return spec['template']['spec'] if kind == 'jobs' else spec


def summary(kind, resource, secret):
    c = container_spec(kind, resource)['containers'][0]
    args = c.get('args', [])
    pin = args[args.index('--reviewer-key-sha256') + 1] if '--reviewer-key-sha256' in args else None
    version = next((e['valueFrom']['secretKeyRef']['key'] for e in c.get('env', [])
                    if e.get('valueFrom', {}).get('secretKeyRef', {}).get('name') == secret), None)
    return c['image'], version, pin


def update(kind, name, secret, image, version, pin):
    resource = describe(kind, name)
    c = container_spec(kind, resource)['containers'][0]
    args = c['args']
    if '--reviewer-key-sha256' not in args:
        sys.exit(f'{name} has no --reviewer-key-sha256; nothing changed.')
    args[args.index('--reviewer-key-sha256') + 1] = pin
    refs = [e for e in c.get('env', []) if e.get('valueFrom', {}).get('secretKeyRef', {}).get('name') == secret]
    if len(refs) != 1:
        sys.exit(f'{name} does not read {secret} exactly once; nothing changed.')
    refs[0]['valueFrom']['secretKeyRef']['key'] = str(version)
    c['image'] = image
    resource.pop('status', None)
    meta = resource['metadata']
    for key in ('uid', 'resourceVersion', 'generation', 'creationTimestamp', 'selfLink'):
        meta.pop(key, None)
    resource['spec']['template'].get('metadata', {}).pop('name', None)
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as handle:
        json.dump(resource, handle)
    gcloud('run', kind, 'replace', handle.name, '--region', REGION)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--studio', required=True, choices=sorted(STUDIOS))
    parser.add_argument('--image', required=True)
    parser.add_argument('--settings-version', required=True, type=int)
    parser.add_argument('--pin', required=True)
    args = parser.parse_args()
    if not IMAGE.fullmatch(args.image) or not re.fullmatch(r'[0-9a-f]{64}', args.pin) or args.settings_version < 1:
        sys.exit('Use the digest-pinned image, a settings version number and the 64-character key fingerprint.')
    service, job, secret = STUDIOS[args.studio]
    gcloud('secrets', 'versions', 'describe', str(args.settings_version), '--secret', secret)  # Must exist.

    print(f'1. Website {service}')
    update('services', service, secret, args.image, args.settings_version, args.pin)
    for _ in range(60):
        live = describe('services', service)
        conditions = {c['type']: c['status'] for c in live.get('status', {}).get('conditions', [])}
        latest = live['status'].get('latestCreatedRevisionName')
        serving = any(t.get('revisionName') == latest and t.get('percent') == 100 for t in live['status'].get('traffic', []))
        if conditions.get('Ready') == 'True' and live['status'].get('latestReadyRevisionName') == latest and serving:
            print(f'   Ready: {latest} serves 100%.')
            break
        if conditions.get('Ready') == 'False':
            sys.exit(f'   The new website revision is NOT Ready; Cloud Run keeps the old one. Film maker left unchanged.\n'
                     f"   {[c.get('message') for c in live['status']['conditions'] if c.get('status') == 'False']}")
        time.sleep(5)
    else:
        sys.exit('   The website did not become Ready in 5 minutes. Film maker left unchanged.')

    print(f'2. Film maker {job}')
    update('jobs', job, secret, args.image, args.settings_version, args.pin)

    print('3. Check')
    a, b = summary('services', describe('services', service), secret), summary('jobs', describe('jobs', job), secret)
    for label, value in (('website', a), ('film maker', b)):
        print(f'   {label:10} image …{value[0][-12:]}  settings v{value[1]}  key {value[2][:12]}…')
    if a != b or a != (args.image, str(args.settings_version), args.pin):
        sys.exit('   They do NOT match. Fix before making films.')
    print('   Both match.')


if __name__ == '__main__':
    main()

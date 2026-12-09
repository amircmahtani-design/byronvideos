#!/usr/bin/env python3
"""Copy the Films narrator voices (Administrator > voices) into Longs. Cloud Shell, no installs.

Reads the database and both namespaces from the live settings secrets, then adds every Films voice
that Longs does not have yet (same ElevenLabs ID and name). Longs voices are kept; Films is only read.
If Longs has no default voice yet, it takes the Films default.
"""
import json
import subprocess
import sys
import urllib.error
import urllib.request

PROJECT = 'badmad-dangerous'


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def settings(secret):
    return json.loads(run('gcloud', 'secrets', 'versions', 'access', 'latest', '--secret', secret, '--project', PROJECT))['config']


def call(method, url, token, body=None):
    request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        sys.exit(f'{method} failed: {error.code} {error.read().decode()[:300]}')


def plain(doc):
    if not doc:
        return {'voices': [], 'default_voice_id': None}
    fields = doc.get('fields', {})
    voices = [{'id': v['mapValue']['fields']['id']['stringValue'], 'name': v['mapValue']['fields']['name']['stringValue']}
              for v in fields.get('voices', {}).get('arrayValue', {}).get('values', [])]
    default = fields.get('default_voice_id', {}).get('stringValue')
    return {'voices': voices, 'default_voice_id': default}


def typed(library):
    return {'fields': {
        'voices': {'arrayValue': {'values': [{'mapValue': {'fields': {'id': {'stringValue': v['id']}, 'name': {'stringValue': v['name']}}}}
                                             for v in library['voices']]}},
        'default_voice_id': {'stringValue': library['default_voice_id']} if library['default_voice_id'] else {'nullValue': None}}}


def main():
    films, longs = settings('byron-service-bootstrap'), settings('byron-longs-bootstrap')
    database = films['firestore']['database']
    if longs['firestore']['database'] != database or longs['firestore']['namespace'] == films['firestore']['namespace']:
        sys.exit('Unexpected settings: Films and Longs should share the database but not the namespace.')
    base = f'https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/{database}/documents/byron_control'
    token = run('gcloud', 'auth', 'print-access-token').strip()
    source = plain(call('GET', f"{base}/{films['firestore']['namespace']}/voices/library", token))
    target_url = f"{base}/{longs['firestore']['namespace']}/voices/library"
    target = plain(call('GET', target_url, token))
    print('Films voices:', ', '.join(v['name'] for v in source['voices']) or 'none')
    print('Longs voices before:', ', '.join(v['name'] for v in target['voices']) or 'none')
    if not source['voices']:
        sys.exit('Films has no saved voices; nothing to copy.')
    have_ids = {v['id'] for v in target['voices']}
    have_names = {v['name'].casefold() for v in target['voices']}
    added = [v for v in source['voices'] if v['id'] not in have_ids and v['name'].casefold() not in have_names]
    merged = {'voices': target['voices'] + added,
              'default_voice_id': target['default_voice_id'] or source['default_voice_id']}
    if len(merged['voices']) > 32:
        sys.exit('That would be more than 32 voices; nothing changed.')
    if merged['default_voice_id'] not in {v['id'] for v in merged['voices']}:
        merged['default_voice_id'] = merged['voices'][0]['id']
    if not added and merged == target:
        print('Longs already has every Films voice; nothing changed.')
        return
    call('PATCH', target_url, token, typed(merged))
    after = plain(call('GET', target_url, token))
    default = next(v['name'] for v in after['voices'] if v['id'] == after['default_voice_id'])
    print('Longs voices now:', ', '.join(v['name'] for v in after['voices']), f'(default: {default})')


if __name__ == '__main__':
    main()

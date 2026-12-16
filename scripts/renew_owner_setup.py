#!/usr/bin/env python3
"""Renew the studio's signed owner-setup authorization; runs locally, publishes nothing.

Reads the current noncredential bootstrap bundle (the BYRON_SERVICE_BOOTSTRAP secret value),
signs a new administration-only authorization for the SAME config and plan with the owner's
Ed25519 private key, verifies it with the studio's own check, and writes a new bundle file.
The private key is read only from the file you name; it is never printed, copied or uploaded.

  python scripts/renew_owner_setup.py --bundle current.json --private-key owner.key --out renewed.json [--days 365]

Then add renewed.json's contents as a new version of the bootstrap secret and point the studio
service and the film job at that version.

If the owner key is lost, add --create-key: a NEW key is generated and saved to --private-key (which
must not exist yet), the bundle's public owner key is replaced, and the new fingerprint is printed.
That fingerprint must then replace --reviewer-key-sha256 in BOTH the studio service and the film job.

To remove the studio's total spending limit, add --remove-spending-limit. The total cap is raised to the
highest value the studio accepts ($10,000,000, in effect no limit) under a NEW spending scope that starts
from zero, so the old record (which held the old cap) is left alone and no "Budget record needs review"
error can follow. The per-film and per-step limits are kept: they stop one runaway film, nothing more.
ElevenLabs and fal still stop at your own account balances.

To make the settings for the LANDSCAPE studio (Longs, longs.badmaddangerous.com) from the Films settings, add
--longs: same owner key, build, accounts, voices' provider keys and limits, but 1920x1080 films, its own web
address, its own film job (byron-renderer-longs) and its own private film list. See hosted/LONGS.md.

After a new build, if scripts/check_release.py says the software list differs, add --sdk-lock with that
build's sdk-lock.json to pin it. The whole release order is in hosted/RELEASING.md.
"""
import argparse
import base64
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from byron_video.administration_runtime import PURPOSE, SETUP_MAX_SECONDS, utc, verify_administration  # noqa: E402
from byron_video.bootstrap_bundle import MAX_BUNDLE_BYTES, parse_bootstrap_bundle  # noqa: E402
from byron_video.hosted_control import canonical, digest  # noqa: E402


UNLIMITED_CENTS = 1_000_000_000  # The highest total the studio's config accepts.


def load_private_key(path):
    """PEM (PKCS#8, unencrypted), raw 32 bytes, or base64 of 32 bytes."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    data = Path(path).read_bytes()
    if b'BEGIN' in data:
        key = load_pem_private_key(data, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise SystemExit('The key file is not an Ed25519 private key.')
        return key
    raw = data if len(data) == 32 else base64.b64decode(data.strip(), validate=True)
    if len(raw) != 32:
        raise SystemExit('The key file is not a 32-byte Ed25519 private key.')
    return Ed25519PrivateKey.from_private_bytes(raw)


LONGS_ORIGIN = 'https://longs.badmaddangerous.com'
LONGS_JOB = 'byron-renderer-longs'
LANDSCAPE = {'width': 1920, 'height': 1080, 'fps': 24}


def make_longs(bundle):
    """Films settings -> Longs settings. Only the frame, address, film job, private film list and spending
    record change; everything else (key, build, accounts, provider key secrets, voice model, limits) is shared."""
    config, plan = bundle['config'], bundle['processing_plan']
    if plan.get('output') == LANDSCAPE or config['identity']['origin'] == LONGS_ORIGIN:
        raise SystemExit('These are already the Longs settings; start from the Films settings.')
    namespace = config['firestore']['namespace']
    config = {**config,
              'target': {**config['target'], 'job_name': LONGS_JOB},
              'firestore': {**config['firestore'], 'namespace': (namespace[:74] + '-longs')},
              'identity': {**config['identity'], 'origin': LONGS_ORIGIN},
              'budget': {**config['budget'], 'scope': config['budget']['scope'][:122] + '-longs'}}
    return {**bundle, 'config': config, 'processing_plan': {**plan, 'output': dict(LANDSCAPE)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--bundle', required=True, type=Path, help='Current bootstrap bundle (JSON) to renew.')
    parser.add_argument('--private-key', required=True, type=Path, help="Owner's Ed25519 private key file.")
    parser.add_argument('--out', required=True, type=Path, help='Where to write the renewed bundle (must not exist).')
    parser.add_argument('--days', type=int, default=365, help='Validity in days (1-366, default 365).')
    parser.add_argument('--create-key', action='store_true', help='Owner key lost: make a new one at --private-key (must not exist).')
    parser.add_argument('--remove-spending-limit', action='store_true',
                        help="Lift the studio's total spending limit (keeps the per-film limit).")
    parser.add_argument('--spending-limit', type=int, metavar='DOLLARS',
                        help='Set a new total spending limit in whole dollars, counted from zero from now on (e.g. 100).')
    parser.add_argument('--sdk-lock', type=Path, metavar='SDK_LOCK_JSON',
                        help="A new build's sdk-lock.json (from its GitHub 'public-runtime-candidate-review' artifact): "
                             'pin that build\'s software list so the studio accepts it. See hosted/RELEASING.md.')
    parser.add_argument('--film-limit', type=int, metavar='DOLLARS',
                        help='Set the most one film may cost, in whole dollars (e.g. 40 for films with many paintings).')
    parser.add_argument('--longs', action='store_true',
                        help='Turn the Films settings into the landscape Longs studio settings (see hosted/LONGS.md).')
    args = parser.parse_args(argv)
    if not 1 <= args.days <= SETUP_MAX_SECONDS // 86400:
        raise SystemExit(f'--days must be between 1 and {SETUP_MAX_SECONDS // 86400}.')
    if args.out.exists():
        raise SystemExit('The output file already exists; choose a new name.')
    bundle = json.loads(args.bundle.read_text(encoding='utf-8-sig').strip())
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
    if args.create_key:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        if args.private_key.exists():
            raise SystemExit('A key file already exists there; nothing was replaced. Choose a new file name.')
        key = Ed25519PrivateKey.generate()
        args.private_key.parent.mkdir(parents=True, exist_ok=True)
        args.private_key.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        bundle['reviewer_public_key_base64'] = base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    else:
        key = load_private_key(args.private_key)
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    if base64.b64encode(public).decode() != bundle.get('reviewer_public_key_base64'):
        raise SystemExit("This private key does not belong to the studio's pinned owner key; nothing was signed.")
    if args.remove_spending_limit and args.spending_limit is not None:
        raise SystemExit('Choose either --remove-spending-limit or --spending-limit, not both.')
    if args.remove_spending_limit or args.spending_limit is not None:
        budget = dict(bundle['config']['budget'])
        cap = UNLIMITED_CENTS if args.remove_spending_limit else args.spending_limit * 100
        if not budget['job_cap_cents'] <= cap <= UNLIMITED_CENTS:
            raise SystemExit(f"The limit must be at least one film's limit (${budget['job_cap_cents'] // 100}); nothing was written.")
        stamp = time.strftime('%Y%m%d%H%M', time.gmtime())
        budget['scope'] = (budget['scope'][:100] + '-cap' + str(cap // 100) + '-' + stamp)[:128]
        budget['approved_total_cap_cents'] = cap
        budget['prior_spend_cents'] = 0
        bundle['config'] = {**bundle['config'], 'budget': budget}
    if args.longs:
        bundle = make_longs(bundle)
    if args.film_limit is not None:
        budget = dict(bundle['config']['budget'])
        cents = args.film_limit * 100
        room = budget['approved_total_cap_cents'] - budget['prior_spend_cents']
        if not budget['operation_cap_cents'] <= cents <= room:
            raise SystemExit(f"The film limit must be between ${-(-budget['operation_cap_cents'] // 100)} and the "
                             f"${room // 100} left under the total limit; nothing was written.")
        bundle['config'] = {**bundle['config'], 'budget': {**budget, 'job_cap_cents': cents}}
    if args.sdk_lock is not None:
        lock_bytes = args.sdk_lock.read_bytes()
        lock = json.loads(lock_bytes)
        if not (isinstance(lock, dict) and set(lock) == {'python', 'packages'} and isinstance(lock['packages'], dict) and lock['packages']):
            raise SystemExit('That is not a build sdk-lock.json (expected "python" and "packages"); nothing was written.')
        bundle['config'] = {**bundle['config'], 'runtime': {**bundle['config']['runtime'],
                                                           'sdk_lock_sha256': hashlib.sha256(lock_bytes).hexdigest()}}
    now = int(time.time())
    payload = {**bundle['acceptance']['payload'], 'schema_version': 1, 'purpose': PURPOSE,
               'config_sha256': digest(bundle['config']), 'plan_sha256': digest(bundle['processing_plan']),
               'issued_at': now - 60, 'expires_at': now - 60 + args.days * 86400,
               'owner_only': True, 'generation_allowed': False, 'provider_calls_allowed': False}
    envelope = {'payload': payload, 'signature': base64.b64encode(key.sign(canonical(payload).encode())).decode()}
    verify_administration(envelope, public, digest(bundle['config']), digest(bundle['processing_plan']))
    renewed = {**bundle, 'acceptance': envelope}
    text = json.dumps(renewed, separators=(',', ':'), sort_keys=True, ensure_ascii=False)
    if len(text.encode('utf-8')) > MAX_BUNDLE_BYTES:
        raise SystemExit('The renewed bundle is larger than Cloud Run allows; nothing was written.')
    parse_bootstrap_bundle(text, hashlib.sha256(public).hexdigest(), administration_only=True)  # Exactly what the studio checks.
    args.out.write_text(text, encoding='utf-8')
    print(f'Renewed owner setup written to {args.out}; valid until {utc(payload["expires_at"])}.')
    if args.sdk_lock is not None:
        print(f"Pinned the new build's software list: sdk_lock_sha256 = {renewed['config']['runtime']['sdk_lock_sha256']}.")
    if args.spending_limit is not None:
        print(f'The total spending limit is now ${args.spending_limit}, counted from zero. The per-film limit is unchanged.')
    if args.film_limit is not None:
        print(f'One film may now cost up to ${args.film_limit}.')
    if args.remove_spending_limit:
        print('The total spending limit is removed. The per-film limit is unchanged; ElevenLabs and fal still stop at your balances.')
    if args.longs:
        print(f"Landscape Longs settings: {LONGS_ORIGIN}, film job {LONGS_JOB}, 1920x1080. "
              'Save them as the FIRST version of a NEW secret (byron-longs-bootstrap); the Films secret stays as it is.')
    if args.create_key:
        print(f'NEW owner key saved to {args.private_key}. Back it up somewhere safe (password manager or private cloud folder).')
        print(f'Set --reviewer-key-sha256 to {hashlib.sha256(public).hexdigest()} on BOTH the studio service and the film job.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Owner-setup renewal script with a synthetic bundle and throwaway keys; no cloud I/O."""
import base64
import hashlib
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from byron_video.bootstrap_bundle import parse_bootstrap_bundle
from test_administration_runtime_stdlib import fixture

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'renew_owner_setup.py'
spec = importlib.util.spec_from_file_location('renew_owner_setup', SCRIPT)
renew = importlib.util.module_from_spec(spec); spec.loader.exec_module(renew)


class RenewOwnerSetupChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        c, p, envelope, _ = fixture()
        self.private = Ed25519PrivateKey.generate()
        public = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        envelope['payload'].update(issued_at=1_700_000_000, expires_at=1_700_000_000 + 7 * 86400)  # Long expired.
        self.bundle = self.root / 'current.json'
        self.bundle.write_text(json.dumps({'schema_version': 1, 'config': c, 'processing_plan': p, 'acceptance': envelope,
                                           'reviewer_public_key_base64': base64.b64encode(public).decode()}), encoding='utf-8')
        self.key_sha = hashlib.sha256(public).hexdigest()
    def tearDown(self): self.temp.cleanup()

    def write_key(self, private, name='owner.pem'):
        path = self.root / name
        path.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        return path

    def test_expired_setup_is_renewed_for_a_year_and_passes_the_studio_check(self):
        out = self.root / 'renewed.json'
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)), '--out', str(out)]), 0)
        text = out.read_text(encoding='utf-8')
        checked = parse_bootstrap_bundle(text, self.key_sha, administration_only=True)
        payload = checked['acceptance']['payload']
        self.assertAlmostEqual(payload['expires_at'] - time.time(), 365 * 86400, delta=120)
        self.assertEqual((payload['owner_only'], payload['generation_allowed'], payload['provider_calls_allowed']), (True, False, False))
        self.assertEqual(json.loads(text)['config'], json.loads(self.bundle.read_text(encoding='utf-8'))['config'])  # Config unchanged.
        self.assertNotIn('PRIVATE', text)

    def test_spending_limit_is_removed_under_a_fresh_scope_and_passes_the_studio_check(self):
        out = self.root / 'nolimit.json'
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)),
                                     '--out', str(out), '--remove-spending-limit']), 0)
        checked = parse_bootstrap_bundle(out.read_text(encoding='utf-8'), self.key_sha, administration_only=True)
        old = json.loads(self.bundle.read_text(encoding='utf-8'))['config']['budget']
        new = checked['config']['budget']
        self.assertEqual(new['approved_total_cap_cents'], renew.UNLIMITED_CENTS)
        self.assertEqual(new['prior_spend_cents'], 0)
        self.assertNotEqual(new['scope'], old['scope'])                       # A fresh record, never the old one.
        self.assertEqual((new['job_cap_cents'], new['operation_cap_cents']), (old['job_cap_cents'], old['operation_cap_cents']))

    def test_longs_settings_make_landscape_films_at_their_own_address_job_and_film_list(self):
        out = self.root / 'longs.json'
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)),
                                     '--out', str(out), '--longs']), 0)
        checked = parse_bootstrap_bundle(out.read_text(encoding='utf-8'), self.key_sha, administration_only=True)  # Same owner key.
        films = json.loads(self.bundle.read_text(encoding='utf-8'))
        config, plan = checked['config'], checked['processing_plan']
        self.assertEqual(plan['output'], {'width': 1920, 'height': 1080, 'fps': 24})
        self.assertEqual(config['identity']['origin'], 'https://longs.badmaddangerous.com')
        self.assertEqual(config['target']['job_name'], 'byron-renderer-longs')
        self.assertNotEqual(config['firestore']['namespace'], films['config']['firestore']['namespace'])
        self.assertNotEqual(config['budget']['scope'], films['config']['budget']['scope'])
        for same in ('runtime', 'secret_resources', 'narration_profile'):
            self.assertEqual(config[same], films['config'][same])
        self.assertEqual(config['identity']['creator_subjects'], films['config']['identity']['creator_subjects'])
        again = self.root / 'twice.json'
        with self.assertRaises(SystemExit):  # Longs settings are made from Films, never from themselves.
            renew.main(['--bundle', str(out), '--private-key', str(self.write_key(self.private)), '--out', str(again), '--longs'])
        self.assertFalse(again.exists())

    def test_film_limit_is_raised_for_films_with_many_paintings(self):
        out = self.root / 'film-limit.json'
        old = json.loads(self.bundle.read_text(encoding='utf-8'))['config']['budget']
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)),
                                     '--out', str(out), '--spending-limit', '100', '--film-limit', '40']), 0)
        new = parse_bootstrap_bundle(out.read_text(encoding='utf-8'), self.key_sha, administration_only=True)['config']['budget']
        self.assertEqual((new['job_cap_cents'], new['approved_total_cap_cents']), (4000, 10000))
        self.assertEqual(new['operation_cap_cents'], old['operation_cap_cents'])
        with self.assertRaises(SystemExit):  # Above the total limit: nothing written.
            renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)), '--out',
                        str(self.root / 'too-much.json'), '--spending-limit', '100', '--film-limit', '101'])
        self.assertFalse((self.root / 'too-much.json').exists())

    def test_spending_limit_can_be_set_to_a_dollar_amount(self):
        out = self.root / 'cap.json'
        old = json.loads(self.bundle.read_text(encoding='utf-8'))['config']['budget']
        dollars = max(100, old['job_cap_cents'] // 100 + 1)
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)),
                                     '--out', str(out), '--spending-limit', str(dollars)]), 0)
        new = parse_bootstrap_bundle(out.read_text(encoding='utf-8'), self.key_sha, administration_only=True)['config']['budget']
        self.assertEqual((new['approved_total_cap_cents'], new['prior_spend_cents']), (dollars * 100, 0))
        self.assertNotEqual(new['scope'], old['scope'])

    def test_new_build_software_list_is_pinned_and_the_release_check_then_passes(self):
        # Live, 24 Nov 2026: a fresh build's sdk-lock no longer matched the settings and the website refused to start.
        lock = self.root / 'sdk-lock.json'
        lock.write_text(json.dumps({'packages': {'fastapi': '0.162.0'}, 'python': '3.12'}, sort_keys=True) + '\n')
        out = self.root / 'pinned.json'
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)),
                                     '--out', str(out), '--sdk-lock', str(lock)]), 0)
        text = out.read_text(encoding='utf-8')
        config = parse_bootstrap_bundle(text, self.key_sha, administration_only=True)['config']
        self.assertEqual(config['runtime']['sdk_lock_sha256'], hashlib.sha256(lock.read_bytes()).hexdigest())
        old = json.loads(self.bundle.read_text(encoding='utf-8'))['config']
        self.assertEqual({k: v for k, v in config.items() if k != 'runtime'}, {k: v for k, v in old.items() if k != 'runtime'})
        spec = importlib.util.spec_from_file_location('check_release', SCRIPT.parent / 'check_release.py')
        check = importlib.util.module_from_spec(spec); spec.loader.exec_module(check)
        lines = check.check(text, self.root, self.key_sha)
        self.assertTrue(any(ok and 'Software list' in m for ok, m in lines))
        stale = check.check(self.bundle.read_text(encoding='utf-8'), self.root, self.key_sha)
        self.assertFalse(all(ok for ok, _ in stale))  # The unpinned settings are reported, not deployed.
        bad = self.root / 'not-a-lock.json'; bad.write_text('{"x": 1}')
        with self.assertRaises(SystemExit):
            renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private, 'k2.pem')),
                        '--out', str(self.root / 'bad.json'), '--sdk-lock', str(bad)])

    def test_lost_key_is_replaced_by_a_new_one_that_the_studio_accepts_under_its_new_pin(self):
        key_file, out = self.root / 'keys' / 'new-owner.pem', self.root / 'renewed.json'
        self.assertEqual(renew.main(['--bundle', str(self.bundle), '--private-key', str(key_file), '--out', str(out), '--create-key']), 0)
        new = renew.load_private_key(key_file).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        text = out.read_text(encoding='utf-8')
        parse_bootstrap_bundle(text, hashlib.sha256(new).hexdigest(), administration_only=True)
        with self.assertRaisesRegex(ValueError, 'cannot nominate its own'):  # The old pin no longer opens it.
            parse_bootstrap_bundle(text, self.key_sha, administration_only=True)
        with self.assertRaisesRegex(SystemExit, 'already exists'):  # A key file is never overwritten.
            renew.main(['--bundle', str(self.bundle), '--private-key', str(key_file), '--out', str(self.root / 'y.json'), '--create-key'])

    def test_wrong_key_signs_nothing_and_output_is_never_overwritten(self):
        out = self.root / 'renewed.json'
        with self.assertRaisesRegex(SystemExit, 'does not belong'):
            renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(Ed25519PrivateKey.generate(), 'other.pem')), '--out', str(out)])
        self.assertFalse(out.exists())
        out.write_text('keep', encoding='utf-8')
        with self.assertRaisesRegex(SystemExit, 'already exists'):
            renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)), '--out', str(out)])
        with self.assertRaisesRegex(SystemExit, 'between 1 and 366'):
            renew.main(['--bundle', str(self.bundle), '--private-key', str(self.write_key(self.private)), '--out', str(self.root / 'x.json'), '--days', '400'])


if __name__ == '__main__': unittest.main()

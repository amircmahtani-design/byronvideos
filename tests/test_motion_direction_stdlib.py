"""Gemini chooses what moves in each painting and checks each clip as it is played; synthetic, no network."""
import json
import tempfile
import unittest
from pathlib import Path

from byron_video import motion_direction as md
from byron_video.elevenlabs_adapter import plan_requests
from byron_video.lean_film import (RETRY_SLOTS, LeanJobStore, LeanLedger, allocations, freeze_inputs, lean_settings,
                                   motion_cents, motion_operation, narration_cents, narration_profile, retry_image_id, retry_slots)
from byron_video.lean_worker import LeanPipeline
from test_cloud_journal_stdlib import Client, PROJECT
from test_lean_film_stdlib import KEY, NS, OWNER, TEXT, images, lean_config
from test_lean_worker_stdlib import ElevenLabs, Fal, Objects, Uploads, LeanWorkerChecks


def gemini(answer):
    return json.dumps({'candidates': [{'content': {'parts': [{'text': json.dumps(answer)}]}}]}).encode()


class Pieces(unittest.TestCase):
    def test_prompt_moves_only_the_chosen_element(self):
        prompt = md.direction_prompt({'move': 'the painting on the wall', 'still': 'the chair and the sea'}, 'BASE')
        self.assertTrue(prompt.startswith('Only the painting on the wall moves'))
        self.assertIn('especially the chair and the sea. BASE', prompt)

    def test_story_parts_follow_placement_or_share_sentences_out(self):
        text = 'One. Two. Three. Four. Five. Six.'
        self.assertEqual(md.excerpts(text, [3, 5], 3), ['One. Two.', 'Three. Four.', 'Five. Six.'])
        self.assertEqual(md.excerpts(text, None, 3), ['One. Two.', 'Three. Four.', 'Five. Six.'])
        self.assertEqual(len(md.excerpts('Only one sentence.', None, 4)), 4)

    def test_choices_are_strict_and_unusable_entries_fall_back(self):
        raw = gemini({'paintings': [{'painting': 1, 'story_is_about': 'x', 'move': 'candle flames.', 'still': 'the sea'},
                                    {'painting': 2, 'story_is_about': 'x', 'move': '', 'still': 'all'}]})
        self.assertEqual(md.parse_choices(raw, 2), [{'move': 'candle flames', 'still': 'the sea'}, None])
        with self.assertRaises(ValueError):
            md.parse_choices(gemini({'paintings': [{'painting': 2, 'move': 'a', 'still': 'b'}]}), 2)

    def test_review_names_another_element_only_when_it_fails(self):
        ok = md.parse_review(gemini({'looks_real': True, 'problem': '', 'move_instead': '', 'still_instead': ''}))
        self.assertEqual(ok, (True, '', None))
        bad = md.parse_review(gemini({'looks_real': False, 'problem': 'the sea rolls backwards', 'move_instead': 'the clouds',
                                      'still_instead': 'the sea and the boat'}))
        self.assertEqual(bad, (False, 'the sea rolls backwards', {'move': 'the clouds', 'still': 'the sea and the boat'}))

    def test_gemini_outage_never_stops_a_film(self):
        class Down:
            def __init__(self, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def post(self, *a, **kw): raise OSError('offline')
        chosen, detail = md.choose(project='badmad-dangerous', paintings=[], story_parts=[], token=lambda: 't', client_factory=Down)
        self.assertEqual((chosen, detail), ([], 'OSError'))

    def test_second_attempts_fit_the_limits_and_are_their_own_paid_steps(self):
        config = lean_config(); settings = lean_settings(config)
        requests = plan_requests(TEXT, narration_profile(config, 'SYNTHETIC_TEST_VOICE'))
        base = sum(narration_cents(r, settings) for r in requests) + 4 * motion_cents(settings)
        self.assertEqual(retry_slots(4, requests, settings, config['budget'], 10_000), RETRY_SLOTS)
        self.assertEqual(retry_slots(4, requests, settings, config['budget'], base + motion_cents(settings)), 1)
        self.assertEqual(retry_slots(4, requests, settings, config['budget'], base), 0)  # A film that just fits still runs.
        ids = [x['id'] for x in images(4)]
        funded = allocations(OWNER, 'job_synthetic_0001', requests, ids, settings, config['budget'], 2)
        again = {motion_operation(OWNER, 'job_synthetic_0001', retry_image_id('job_synthetic_0001', k)) for k in (1, 2)}
        self.assertTrue(again <= set(funded))
        self.assertNotEqual(retry_image_id('job_synthetic_0001', 1), retry_image_id('job_synthetic_0001', 2))


class WorkerChecks(LeanWorkerChecks):
    """The full worker with a director and a reviewer; reuses the lean worker fixtures."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name).resolve()
        self.client, self.config = Client(), lean_config()
        self.store = LeanJobStore(self.client, project_id=PROJECT, namespace=NS, transaction_runner=self.client.run)
        config = self.config
        profile = narration_profile(config, 'SYNTHETIC_TEST_VOICE')
        build = lambda job_id: freeze_inputs(owner_id=OWNER, job_id=job_id, script=TEXT, narrated_text=TEXT, images=images(4),
            voice={'id': 'SYNTHETIC_TEST_VOICE', 'name': 'Narrator'}, profile=profile, requests=plan_requests(TEXT, profile),
            settings=lean_settings(config), budget=config['budget'], request_sha256='b' * 64, retries=self.retries,
            motion_direction=True)
        self.job, _ = self.store.reserve(OWNER, KEY, 'b' * 64, build)
        self.objects, self.calls, self.compose_fails = Objects(), [], False
        from byron_video.provider_execution import FileResponseStore
        self.responses = FileResponseStore(self.root / 'responses')
        self.reviews, self.prompts, self.directed = [], [], []

    retries = 2
    verdicts = {}  # (painting, attempt) -> (looks_real, instead)

    def director(self, *, paintings, story_parts):
        self.directed.append(len(story_parts))
        return [{'move': f'element {i}', 'still': 'the sea'} for i in range(1, len(paintings) + 1)], {'model': 'synthetic'}

    def reviewer(self, *, clip_path, painting, direction):
        position, attempt = int(direction['move'].split()[-1]), 2 if direction['move'].startswith('instead') else 1
        self.reviews.append((position, attempt))
        ok, instead = self.verdicts.get((position, attempt), (True, None))
        return ok, {'model': 'synthetic'}, instead

    def still(self, original, out):
        Path(out).write_bytes(b'clip-still'); return Path(out)

    def pipeline(self, eleven, fal):
        pipe = super().pipeline(eleven, fal)
        pipe.director, pipe.reviewer, pipe.still_clip = self.director, self.reviewer, self.still
        return pipe

    def run_film(self):
        fal = PromptFal(self.prompts)
        job = self.pipeline(ElevenLabs(), fal).run(self.job.id)
        self.assertEqual(job.status, 'complete', job.message)
        return job, fal, self.store.get(OWNER, self.job.id).steps

    def test_chosen_movement_goes_to_fal_and_good_clips_are_kept(self):
        self.verdicts = {}
        job, fal, steps = self.run_film()
        self.assertEqual(self.directed, [4])
        self.assertEqual(len(fal.submitted), 4)  # No second attempts were needed: nothing extra paid.
        self.assertTrue(all(p.startswith(f'Only element {i} moves') for i, p in enumerate(self.prompts, 1)))
        self.assertEqual([steps[f'clip_{i}']['source'] for i in range(1, 5)], ['first'] * 4)
        self.assertLess(job.public()['actual_cost_cents'], job.public()['expected_cost_cents'])  # Unused retries never charged.

    def test_a_clip_that_does_not_look_real_is_made_again_with_something_else_moving(self):
        self.verdicts = {(2, 1): (False, {'move': 'instead 2', 'still': 'the train'}), (2, 2): (True, None),
                         (3, 1): (False, {'move': 'instead 3', 'still': 'the river'}), (3, 2): (False, {'move': 'x', 'still': 'y'})}
        job, fal, steps = self.run_film()
        self.assertEqual(len(fal.submitted), 6)
        self.assertEqual(fal.submitted[4:], [retry_image_id(self.job.id, 1), retry_image_id(self.job.id, 2)])
        self.assertTrue(self.prompts[4].startswith('Only instead 2 moves') and 'especially the train' in self.prompts[4])
        self.assertEqual([steps[f'clip_{i}']['source'] for i in range(1, 5)], ['first', 'again', 'still', 'first'])

    def test_without_a_free_second_attempt_the_painting_holds_still(self):
        self.verdicts = {(1, 1): (False, {'move': 'instead 1', 'still': 'a'}), (2, 1): (False, {'move': 'instead 2', 'still': 'b'}),
                         (3, 1): (False, {'move': 'instead 3', 'still': 'c'}), (1, 2): (True, None), (2, 2): (True, None)}
        job, fal, steps = self.run_film()
        self.assertEqual(len(fal.submitted), 6)  # Two second attempts, never a third.
        self.assertEqual(sorted(steps[f'clip_{i}']['source'] for i in (1, 2, 3)), ['again', 'again', 'still'])

    def test_rerun_after_a_failure_reuses_every_decision_and_pays_nothing_more(self):
        self.verdicts = {(2, 1): (False, {'move': 'instead 2', 'still': 'b'}), (2, 2): (True, None)}
        self.compose_fails = True
        fal = PromptFal(self.prompts)
        self.assertEqual(self.pipeline(ElevenLabs(), fal).run(self.job.id).status, 'failed')
        sent, reviewed = len(fal.submitted), len(self.reviews)
        self.compose_fails = False
        self.assertEqual(self.pipeline(ElevenLabs(), fal).run(self.job.id).status, 'complete')
        self.assertEqual((len(fal.submitted), len(self.reviews), self.directed), (sent, reviewed, [4]))

    # The base class's own tests run against legacy single-prompt behaviour in test_lean_worker_stdlib.
    test_rerun_skips_verified_steps_and_never_pays_twice = None
    test_uncertain_paid_step_stops_and_is_not_retried = None
    test_failure_message_names_step_service_and_cause = None
    test_full_length_story_runs_sentence_by_sentence_end_to_end = None
    test_stop_mid_animation_sends_no_further_paid_requests = None
    test_skipped_narration_stops_before_any_painting_is_animated = None
    test_placement_bounds_keep_crossfades_and_order = None
    test_own_check_failure_names_the_check_and_the_line_that_raised = None
    test_timing_accepts_silent_punctuation_but_names_a_word_without_time = None
    test_last_word_overrunning_by_rounding_is_settled_but_real_overrun_is_named = None
    test_title_line_goes_on_the_card_not_the_byline = None
    test_small_original_is_the_exact_anchor = None


class PromptFal(Fal):
    def __init__(self, prompts):
        super().__init__(); self.prompts = prompts
    def submit(self, request):
        self.prompts.append(request['body']['prompt'])
        return super().submit(request)
    def status(self, value):
        return 'COMPLETED'


class StillClip(unittest.TestCase):
    def test_still_clip_is_ten_seconds_of_the_painting(self):
        import shutil, subprocess
        if not shutil.which('ffmpeg'):
            self.skipTest('ffmpeg not installed')
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / 'p.png'; Image.new('RGB', (601, 901), (120, 80, 40)).save(src)
            out = md.still_clip(src, Path(folder) / 'still.mp4')
            info = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=width,height',
                                              '-of', 'json', str(out)], capture_output=True, check=True).stdout)
            self.assertAlmostEqual(float(info['format']['duration']), 10, delta=.2)
            self.assertEqual(info['streams'][0]['height'], 768)


if __name__ == '__main__':
    unittest.main()


class SwitchedOff(unittest.TestCase):
    def test_new_films_animate_as_before_with_nothing_extra_reserved(self):
        from byron_video.lean_film import MOTION_DIRECTION
        self.assertFalse(MOTION_DIRECTION)
        config = lean_config(); profile = narration_profile(config, 'SYNTHETIC_TEST_VOICE')
        inputs = freeze_inputs(owner_id=OWNER, job_id='job_synthetic_0002', script=TEXT, narrated_text=TEXT, images=images(4),
            voice={'id': 'SYNTHETIC_TEST_VOICE', 'name': 'Narrator'}, profile=profile, requests=plan_requests(TEXT, profile),
            settings=lean_settings(config), budget=config['budget'], request_sha256='b' * 64, retries=2)
        self.assertEqual((inputs['motion_direction'], inputs['retries']), (False, 0))
        self.assertEqual(len(inputs['allocations']), len(plan_requests(TEXT, profile)) + 4)  # No second attempts reserved.

"""One lean film per Cloud Run job execution: narration → animation → 5/2/3 film.

Run as `python3 -m byron_video.lean_worker --bootstrap-env NAME --reviewer-key-sha256 PIN
--lean-generation` with the film id in --job or BYRON_LEAN_JOB_ID. Config comes only from
the signed setup bundle; provider keys come from Secret Manager via the attached worker
identity. Each step's verified output is saved privately and recorded; a rerun skips it.
Unknown paid outcomes stop the film with a plain message and are never resent.
"""
import argparse
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import time
import traceback
from types import SimpleNamespace

from PIL import Image, ImageOps

from .elevenlabs_adapter import fingerprint, plan_requests
from .hosted_control import JOB_ID, Principal, VerifiedImage, canonical, require
from .narration_media import MAX_SECONDS
from .lean_film import (LeanBudgetExceeded, LeanJobStore, LeanLedger, LeanObjects, lean_activation, lean_settings,
                        motion_approval, motion_cents, motion_operation, narration_approval, owner_for, retry_image_id)
from .provider_execution import ProviderOutcomeUnknown, plan_anchored_motion, submit_motion_once
from .narration_check import NarrationSkipped, check as check_narration
from .scene_placement import place
from . import motion_direction
from .spoken_text import BYLINE, prepare_story

AUDIO = {'integrated_lufs': -16, 'true_peak_dbfs': -1, 'lra': 11}
ANCHOR_BYTES = 4 * 1024 * 1024
UNCERTAIN = ('A paid step could not be confirmed, so it was not repeated and nothing was charged twice. '
             'Ask the studio owner to check this film before trying again.')
TOO_SLOW = ('The painting animations took longer than expected. Nothing was charged twice; '
            'ask the studio owner to run this same film again to collect them.')
MESSAGE_LIMIT = 500  # LeanJobStore.fail accepts up to 500 characters.
GENERIC = 'Your film could not be finished. Nothing was charged twice. Ask the studio owner to check this film.'
# Plain words for the owner: where it stopped and what to fix. Never keys, text or URLs.
STAGES = {'preparing': 'while getting ready', 'narration': 'at the narration (ElevenLabs)',
          'animation': 'at the painting animations (fal)', 'assembly': 'while putting the film together',
          'saving': 'while saving the finished film'}
NAMES = {'elevenlabs': 'ElevenLabs', 'fal': 'fal'}
REASONS = {
    'no_credit': '{p} says the account is out of credit or money. Top it up, then try again.',
    'key_rejected': '{p} did not accept the saved key, or the key is missing a permission. Save a new key in Administrator.',
    'key_unavailable': 'the saved {p} key could not be read. Save the key again in Administrator.',
    'voice_missing': 'ElevenLabs could not find the chosen narrator voice. Check the Voice ID in Administrator.',
    'busy': '{p} is busy or limiting requests right now. Wait a few minutes, then try again.',
    'provider_down': '{p} had a problem on their side. Wait a few minutes, then try again.',
    'timeout': '{p} took too long to answer.',
    'network': 'the studio could not reach {p}.',
    'rejected': '{p} refused the request.',
    'unverified': 'the answer from {p} could not be checked.',
    'saving': '{p} answered, but the studio could not save or check the result.',
}


def explain(stage, error):
    """One plain sentence naming the step, the service and the cause, plus a short code for Amir."""
    where = STAGES.get(stage, 'while making the film')
    if isinstance(error, ProviderOutcomeUnknown):
        name = NAMES.get(error.provider or '', error.provider or 'the service')
        cause = REASONS.get(error.reason, REASONS['unverified']).format(p=name)
        code = ' '.join(x for x in (error.provider or '', error.reason, error.detail) if x)
    elif isinstance(error, LeanTimeout):
        return TOO_SLOW
    elif isinstance(error, NarrationSkipped):
        near = (error.detail.get('runs') or [{}])[0].get('near', '')
        message = (f'Stopped at the narration check: the voice skipped part of the story (near “{near}…”). '
                   'No painting was animated, so nothing was charged for animation. Press “I’ve fixed it — try again” '
                   f"to record it again. (Code: narration skipped {error.detail.get('missing_words', '?')} words)")
        return message if len(message) <= 300 else message[:297] + '...'
    else:
        # Our own check: say exactly which one failed and where, so nobody has to dig through logs.
        code = f'{type(error).__name__[:40]} at {raised_at(error)}'
        detail = ' '.join(str(error).split()) or 'no detail given'
        head, tail = f'Stopped {where}: a studio check failed: “', f'”. Nothing was charged twice. (Code: {code})'
        room = MESSAGE_LIMIT - len(head) - len(tail)
        return head + (detail if len(detail) <= room else detail[:room - 3] + '...') + tail
    message = f'Stopped {where}: {cause} Nothing was charged twice. (Code: {code})'
    return message if len(message) <= 300 else message[:297] + '...'

def raised_at(error):
    """'file.py:line in function' of the studio code that raised, skipping the shared require() helpers."""
    frames = traceback.extract_tb(error.__traceback__) if error.__traceback__ else []
    ours = [f for f in frames if f.name != 'require'] or frames
    if not ours:
        return 'unknown place'
    frame = ours[-1]
    return f'{Path(frame.filename).name}:{frame.lineno} in {frame.name}'[:120]


class LeanTimeout(RuntimeError):
    pass

class LeanStopped(RuntimeError):
    """The owner pressed Stop; the film is already marked stopped, so the worker just exits."""


def narrate(*, owner_id, job_id, text, profile, approval, journal, transport, response_store, job_root, expected_ffmpeg_version):
    """Exact full text, each planned chunk at most once; then decode, join, normalize."""
    from .provider_execution import execute_narration_once
    from .elevenlabs_release import build_narration_candidate
    execute_narration_once(owner_id=owner_id, job_id=job_id, text=text, profile=profile, approval=approval,
                           journal=journal, transport=transport, response_store=response_store)
    return build_narration_candidate(owner_id=owner_id, job_id=job_id, text=text, profile=profile, approval=approval,
        journal=journal, response_store=response_store, expected_profile_sha256=fingerprint(profile),
        expected_text_sha256=hashlib.sha256(text.encode()).hexdigest(), job_root=job_root,
        expected_ffmpeg_version=expected_ffmpeg_version, audio_settings=AUDIO, source_kind='provider_receipts')


def style_for(output):
    from .lean_composition import style_for as chosen
    return chosen(output)


def compose(**arguments):
    from .lean_composition import compose_film
    return compose_film(**arguments)


def motion_anchor(data, content_type):
    """fal anchor: the original bytes, or (only above 4 MB) a deterministic JPEG reduction."""
    if len(data) <= ANCHOR_BYTES:
        return data, content_type
    with Image.open(io.BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image).convert('RGB')
        for side in (2048, 1600, 1280):
            copy = image.copy(); copy.thumbnail((side, side), Image.Resampling.LANCZOS)
            out = io.BytesIO(); copy.save(out, format='JPEG', quality=90)
            if len(out.getvalue()) <= ANCHOR_BYTES:
                return out.getvalue(), 'image/jpeg'
    raise ValueError('The painting could not be prepared for animation.')


def sha(data):
    return hashlib.sha256(data).hexdigest()

def story_title(script):
    """The script's title line for the silent opening card: the first set-aside heading that is not a byline.
    The same rule (spoken_text.prepare_story) already keeps it out of the narration and captions."""
    headings = prepare_story(script)[1]['heading'] if isinstance(script, str) else []
    return next((line for line in headings if not BYLINE.match(line)), None)


ROUNDING_SECONDS = 1e-6  # Word offsets and the decoded length can differ by float rounding (seen: 1e-14 s on the last word).

def settle_word_times(report):
    """Pull word times that overrun the narration by rounding only (≤ 1 µs) back onto its end.
    The saved report is untouched; larger overruns are left for the checks to name."""
    duration = report['duration_seconds']
    def settle(value):
        return duration if type(value) in (int, float) and duration < value <= duration + ROUNDING_SECONDS else value
    return {**report, 'words': [{**w, 'start': settle(w['start']), 'end': settle(w['end'])} for w in report['words']]}

def lean_timing(job, report, source_reviews=None):
    """Scene timing from the narration's word times, like generation_coordinator.narration_timing
    (paragraphs when they match the paintings, else sentence ends near equal shares) but for narrations
    of any length up to MAX_SECONDS. That module and its validator are fingerprint-locked to 15 minutes."""
    frozen = job.snapshot; images = frozen['images']; text = frozen['narrated_text']
    duration, words, count = report['duration_seconds'], report['words'], len(images)
    require(report.get('exact_text') == text and report.get('media_verified') is True, 'Timing requires the exact verified narration.')
    require(type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= MAX_SECONDS and count >= 1,
            'Invalid narration coverage.')
    require(isinstance(words, list) and bool(words), 'Narration word timings required.')
    # Same rule as portrait_composition.validate_words: punctuation on its own (a spaced "—" or "…")
    # may take no time; any token with a letter or digit must have a positive duration.
    for w in words:
        spoken = bool(re.search(r'\w', w.get('text', '')))
        require(0 <= w['start'] <= w['end'] <= duration and (w['end'] > w['start'] or not spoken),
                f"Narration word timing is invalid: “{w.get('text', '')[:40]}” at {w['start']}–{w['end']} s "
                f"(narration is {duration} s, character {w.get('char_start', '?')}).")
    paragraph_starts = [m.end() for m in re.finditer(r'\n\s*\n', text)]
    paragraph_times = [0.0] + [next((w['start'] for w in words if w.get('char_start', -1) >= s), duration) for s in paragraph_starts]
    if len(paragraph_times) == count:
        bounds = paragraph_times + [duration]
    else:
        candidates = sorted({w['end'] for w in words if re.search(r'[.!?;]$', w.get('text', ''))})
        bounds, minimum = [0.0], min(3.0, duration / (count * 2))
        for index in range(1, count):
            target = duration * index / count
            options = [t for t in candidates if bounds[-1] + minimum <= t <= duration - (count - index) * minimum
                       and abs(t - target) <= duration / count * .35]
            bounds.append(min(options, key=lambda t: abs(t - target)) if options else target)
        bounds.append(duration)
    scenes = [{'image_id': image['id'], 'start_seconds': 0 if i == 0 else bounds[i] - .35,
               'end_seconds': duration if i == count - 1 else bounds[i + 1] + .35} for i, image in enumerate(images)]
    return {'schema_version': 1, 'source': 'exact_narration_word_times', 'narration_text_sha256': hashlib.sha256(text.encode()).hexdigest(),
            'audio_sha256': report['audio_sha256'], 'word_timing_sha256': fingerprint(words),
            'duration_seconds': duration, 'crossfade_seconds': .7, 'scenes': scenes}, None


def with_bounds(timing, bounds, overlap=0.35):
    """Same scene layout as narration_timing (0.7 s crossfades), at the chosen boundaries."""
    last = len(timing['scenes']) - 1
    scenes = [{**scene, 'start_seconds': 0 if i == 0 else bounds[i] - overlap,
               'end_seconds': timing['duration_seconds'] if i == last else bounds[i + 1] + overlap}
              for i, scene in enumerate(timing['scenes'])]
    return {**timing, 'scenes': scenes, 'source': 'painting_placement'}


class LeanPipeline:
    def __init__(self, *, owner_id, jobs, ledger_factory, uploads, objects, response_factory, narration_transport,
                 motion_transport, ffmpeg_version, workspace, activation_check=lambda: True, narrate=narrate, compose=compose,
                 timing=None, sleep=time.sleep, clock=time.monotonic, poll_seconds=5,
                 motion_deadline_seconds=1200, read_failures=6, placer=None, checker=None, output=None,
                 director=None, reviewer=None, still_clip=motion_direction.still_clip):
        self.owner, self.jobs, self.ledger_factory, self.uploads, self.objects = owner_id, jobs, ledger_factory, uploads, objects
        self.response_factory, self.narration, self.motion = response_factory, narration_transport, motion_transport
        self.ffmpeg_version, self.workspace, self.check = ffmpeg_version, Path(workspace), activation_check
        self.narrate, self.compose, self.timing, self.sleep, self.clock = narrate, compose, timing or lean_timing, sleep, clock
        self.poll, self.deadline, self.read_failures = poll_seconds, motion_deadline_seconds, read_failures
        self.placer, self.checker = placer, checker
        self.director, self.reviewer, self.still_clip = director, reviewer, still_clip  # motion_direction (Gemini).
        self.output = output  # The signed plan's fixed frame size; None keeps the portrait default.

    def run(self, job_id):
        require(isinstance(job_id, str) and bool(JOB_ID.fullmatch(job_id)), 'Invalid film reference.')
        self.check()
        job = self.jobs.begin(self.owner, job_id)
        if job.status == 'complete' or job.stopped_by_owner:
            return job
        ledger = None; self.stage = 'preparing'
        try:
            ledger = self.ledger_factory(job.id)
            return self._run(job, ledger)
        except LeanStopped:
            print(json.dumps({'job_id': job.id, 'stopped_by_owner': True, 'stage': self.stage}), file=sys.stderr)
            self._cost(job, ledger)
            return self.jobs.get(self.owner, job.id)
        except LeanBudgetExceeded as error:
            message = str(error)
        except Exception as error:
            message = explain(self.stage, error)
            print(json.dumps({'job_id': job.id, 'failed_stage': self.stage, 'message': message}), file=sys.stderr)
            traceback.print_exc()  # Our own code paths only; provider errors carry no keys or bodies.
        self._cost(job, ledger)
        return self.jobs.fail(self.owner, job.id, message)

    def _cost(self, job, ledger):
        try:
            i = job.inputs
            self.jobs.record_cost(self.owner, job.id, ledger.summary(i['plan_id'], i['plan_sha256'], i['allocations']))
        except Exception:
            pass  # Status display only; the ledger itself is authoritative.

    def _progress(self, job, value, message):
        self.check()
        self.halt_if_stopped(job)
        self.jobs.progress(self.owner, job.id, value, message)

    def halt_if_stopped(self, job):
        """Checkpoint for the owner's Stop: before each paid request and at every progress update."""
        if self.jobs.get(self.owner, job.id).stopped_by_owner:
            raise LeanStopped()

    def _run(self, job, ledger):
        inputs = job.inputs
        root = self.workspace / (job.id + '-' + secrets.token_hex(4))
        root.mkdir(parents=True, mode=0o700)
        self.check()
        ledger.fund(inputs['plan_id'], inputs['plan_sha256'], inputs['allocations'])  # Idempotent whole-film reservation.
        journal = ledger.operations(inputs['plan_id'], inputs['plan_sha256'], self.check)
        self.stage = 'narration'
        self._progress(job, 10, 'Recording the narration…')
        report, audio = self._narration(job, journal, root)
        report = settle_word_times(report)
        self._cost(job, ledger)
        if self.checker is not None:  # Listen back before any painting is animated (and paid for).
            heard, detail = self.checker(text=inputs['narrated_text'], audio_path=audio)
            print(json.dumps({'job_id': job.id, 'narration_check': heard, 'detail': detail}), file=sys.stderr)
            if heard is False:
                raise NarrationSkipped(detail)
        self.stage = 'animation'
        # Where each painting falls in the story: decided before animating, so Gemini can choose what moves in each
        # painting from the part of the story it illustrates (motion_direction). Any failure keeps the paragraph split.
        bounds, placement = self._place(job, report, root)
        directions = self._directions(job, root, placement)
        clips = self._animation(job, journal, root, directions)
        self._cost(job, ledger)
        self.stage = 'assembly'
        self._progress(job, 85, 'Putting your film together…')
        snapshot = {'images': [{'id': x['id'], 'sha256': x['sha256']} for x in inputs['images']], 'input_order': inputs['input_order'],
                    'narrated_text': inputs['narrated_text'], 'processing_plan': {'narration_profile': inputs['narration_profile']}}
        timing, _ = self.timing(SimpleNamespace(snapshot=snapshot), report, {x['id']: {} for x in inputs['images']})
        scenes = [{'image_id': x['id'], 'original_path': self._original(x, root), 'clip_path': clips[x['position']]} for x in inputs['images']]
        if bounds:
            timing = with_bounds(timing, bounds)
        output = root / 'film' / 'film.mp4'
        self.halt_if_stopped(job)
        frame = {'style': style_for(self.output)} if self.output is not None else {}
        manifest = self.compose(root=root, narration_wav=audio, report=report, timing=timing, scenes=scenes, output=output, **frame,
                                cancel=lambda: self.halt_if_stopped(job),
                                join_threshold=inputs['settings']['join_difference_threshold'], title=story_title(inputs['script']),
                                title_seconds=inputs.get('title_seconds', 2),  # Films saved before the choice existed: 2 s.
                                **({'byline': inputs['byline']} if inputs.get('byline') else {}))  # Else "Lord Byron".
        self.stage = 'saving'
        self._progress(job, 95, 'Saving your film…')
        video = self.objects.put_file(self.owner, job.id, 'film', output, 'video/mp4')
        saved = self.objects.put(self.owner, job.id, 'film-manifest', canonical({**manifest, 'timing': timing, 'placement': placement}).encode(), 'application/json')
        self.check()
        return self.jobs.complete(self.owner, job.id, {'video': video, 'manifest': saved, 'duration_seconds': manifest['duration_seconds'],
                                                       'flagged_joins': manifest.get('flagged_joins', 0), 'joins': manifest.get('joins', [])})

    def _narration(self, job, journal, root):
        folder = root / 'narration'
        step = job.steps.get('narration')
        if step:  # Verified saved narration: reuse, never request again.
            report = json.loads(self.objects.read(self.owner, job.id, step['report']))
            require(fingerprint(report) == step['report_sha256'], 'Saved narration report changed.')
            folder.mkdir(mode=0o700)
            audio = self.objects.save(self.owner, job.id, step['audio'], folder / 'narration.wav')
            require(sha(audio.read_bytes()) == report['audio_sha256'], 'Saved narration audio changed.')
            return report, audio
        inputs = job.inputs
        text, profile = inputs['narrated_text'], inputs['narration_profile']
        requests = plan_requests(text, profile)
        approval = narration_approval(job.id, requests, inputs['settings'], inputs['budget'])
        report = self.narrate(owner_id=self.owner, job_id=job.id, text=text, profile=profile, approval=approval, journal=journal,
                              transport=self.narration, response_store=self.response_factory(job.id), job_root=folder,
                              expected_ffmpeg_version=self.ffmpeg_version)
        require(report.get('exact_text') == text and report.get('media_verified') is True, 'Narration differs from the exact story.')
        skips = [(p['char_start'], p['char_end']) for p in report.get('parts', []) if p.get('possible_skip')]
        clipped = [(p['char_start'], p['char_end']) for p in report.get('parts', []) if p.get('loud_start')]
        if skips or clipped:  # Recorded in the saved narration report as well; shown here for the owner's log.
            print(json.dumps({'job_id': job.id, 'narration_possible_skips': skips, 'narration_loud_starts': clipped}), file=sys.stderr)
        audio = folder / 'narration.wav'
        require(sha(audio.read_bytes()) == report['audio_sha256'], 'Narration audio changed.')
        self.jobs.record_step(self.owner, job.id, 'narration', {
            'audio': self.objects.put_file(self.owner, job.id, 'narration', audio, 'audio/wav'),
            'report': self.objects.put(self.owner, job.id, 'narration-report', canonical(report).encode(), 'application/json'),
            'report_sha256': fingerprint(report), 'duration_seconds': report['duration_seconds']})
        return report, audio

    def _original(self, image, root):
        path = root / 'originals' / f"painting-{image['position']}{'.png' if image['content_type'] == 'image/png' else '.jpg'}"
        if path.exists():
            return path
        path.parent.mkdir(exist_ok=True, mode=0o700)
        record = VerifiedImage(**{k: image[k] for k in VerifiedImage.__dataclass_fields__})
        stream = self.uploads.read_original(Principal(self.owner), record)
        try:
            data = stream.read()
        finally:
            stream.close()
        require(sha(data) == image['sha256'], 'The original painting changed.')
        path.write_bytes(data)
        return path

    def _anchor(self, job, image, root):
        name = f"anchor_{image['position']}"
        ref = job.steps.get(name)
        if ref:
            return self.objects.read(self.owner, job.id, ref), ref['content_type']
        data, mime = motion_anchor(self._original(image, root).read_bytes(), image['content_type'])
        self.jobs.record_step(self.owner, job.id, name, self.objects.put(self.owner, job.id, f"anchor-{image['position']}", data, mime))
        return data, mime

    def _place(self, job, report, root):
        inputs = job.inputs
        if self.placer is None or inputs['settings'].get('painting_placement', 'gemini') != 'gemini':
            return None, {'method': 'paragraphs'}
        # Each painting appears when the story reaches it; any failure keeps the paragraph split.
        bounds, detail = self.placer(text=inputs['narrated_text'], words=report['words'], duration=report['duration_seconds'],
                                     paintings=[self._original(x, root).read_bytes() for x in inputs['images']])
        placement = detail if bounds else {'method': 'paragraphs', 'fallback': detail}
        print(json.dumps({'job_id': job.id, 'placement': placement}), file=sys.stderr)
        return bounds, placement

    def _directions(self, job, root, placement):
        """What moves in each painting ({'move','still'} or None), chosen once and saved so a resumed film asks fal
        for exactly the same thing. Films saved before this existed keep the studio's single motion prompt."""
        inputs, images = job.inputs, job.inputs['images']
        if not inputs.get('motion_direction'):
            return [None] * len(images)
        step = job.steps.get('directions')
        if step:
            return step['paintings']
        chosen, detail = [None] * len(images), 'not checked'
        if self.director is not None:
            parts = motion_direction.excerpts(inputs['narrated_text'], placement.get('sentences'), len(images))
            chosen, detail = self.director(paintings=[self._original(x, root).read_bytes() for x in images], story_parts=parts)
        print(json.dumps({'job_id': job.id, 'directions': chosen, 'detail': detail}), file=sys.stderr)
        self.jobs.record_step(self.owner, job.id, 'directions', {'paintings': chosen})
        return chosen

    def _prompt(self, job, direction):
        base = job.inputs['settings']['motion_prompt']
        return motion_direction.direction_prompt(direction, base) if direction else base

    def _submit(self, job, journal, root, image, request_image_id, direction):
        inputs = job.inputs
        settings, budget = inputs['settings'], inputs['budget']
        data, mime = self._anchor(job, image, root)
        request = plan_anchored_motion(image_id=request_image_id, original_bytes=data, content_type=mime,
                                       original_sha256=sha(data), prompt=self._prompt(job, direction))
        require(inputs['allocations'].get(motion_operation(self.owner, job.id, request_image_id)) == motion_cents(settings),
                'Animation quote differs from the funded film.')
        self.check()
        self.halt_if_stopped(job)  # Stop pressed: send no further paid animations.
        return submit_motion_once(owner_id=self.owner, job_id=job.id, request=request,
                                  approval=motion_approval(job.id, request, settings, budget), journal=journal, transport=self.motion)

    def _review(self, job, root, image, attempt, ref, direction):
        """Gemini watches the clip as the film plays it; the verdict is saved so a resumed film decides the same way."""
        name = f"review_{image['position']}_{attempt}"
        saved = self.jobs.get(self.owner, job.id).steps.get(name)
        if saved:
            return saved
        ok, detail, instead = None, 'not checked', None
        if self.reviewer is not None and job.inputs.get('motion_direction'):
            folder = root / 'review'; folder.mkdir(exist_ok=True, mode=0o700)
            path = self.objects.save(self.owner, job.id, ref, folder / f"clip-{image['position']}-{attempt}.mp4")
            ok, detail, instead = self.reviewer(clip_path=path, painting=self._original(image, root).read_bytes(), direction=direction)
        verdict = {'video': ref, 'looks_real': ok, 'detail': detail, 'instead': instead}
        print(json.dumps({'job_id': job.id, 'painting': image['position'], 'attempt': attempt, 'looks_real': ok, 'detail': detail,
                          'instead': instead}), file=sys.stderr)
        self.jobs.record_step(self.owner, job.id, name, verdict)
        return verdict

    def _still(self, job, root, image):
        folder = root / 'still'; folder.mkdir(exist_ok=True, mode=0o700)
        path = self.still_clip(self._original(image, root), folder / f"still-{image['position']}.mp4")
        return self.objects.put(self.owner, job.id, f"still-{image['position']}", path.read_bytes(), 'video/mp4')

    def _decide(self, job, journal, root, image, attempt, verdict, handle_id):
        """After a clip is checked: keep it, ask fal once more with something else moving, or hold the painting still.
        Returns a (handle, direction) to wait for when a second attempt was sent, else None."""
        position = image['position']
        if verdict['looks_real'] is not False:  # True, or the check could not run: use the clip as it is.
            self.jobs.record_step(self.owner, job.id, f'clip_{position}', {'video': verdict['video'], 'request_id': handle_id,
                                                                          'image_id': image['id'], 'source': 'first' if attempt == 1 else 'again'})
            return None
        steps = self.jobs.get(self.owner, job.id).steps
        used = sum(1 for name in steps if name.startswith('again_'))
        if attempt == 1 and verdict['instead'] and used < job.inputs.get('retries', 0):
            again = {'slot': used + 1, 'direction': verdict['instead']}
            self.jobs.record_step(self.owner, job.id, f'again_{position}', again)
            return self._submit(job, journal, root, image, retry_image_id(job.id, again['slot']), again['direction']), again['direction']
        self.jobs.record_step(self.owner, job.id, f'clip_{position}', {'video': self._still(job, root, image), 'request_id': handle_id,
                                                                      'image_id': image['id'], 'source': 'still'})
        return None

    def _animation(self, job, journal, root, directions=None):
        inputs, pending = job.inputs, {}
        directions = directions or [None] * len(inputs['images'])
        total = len(inputs['images'])
        for image in inputs['images']:  # Submit every painting first (or pick up where a stopped run left off), then poll.
            position, steps = image['position'], self.jobs.get(self.owner, job.id).steps
            if f'clip_{position}' in steps:
                continue
            first = directions[position - 1]
            again = steps.get(f'again_{position}')
            if again:
                verdict = steps.get(f'review_{position}_2')
                if verdict:
                    self._decide(job, journal, root, image, 2, verdict, None)
                    continue
                handle = self._submit(job, journal, root, image, retry_image_id(job.id, again['slot']), again['direction'])
                pending[position] = (image, handle, 2, again['direction'])
                continue
            verdict = steps.get(f'review_{position}_1')
            if verdict:
                sent = self._decide(job, journal, root, image, 1, verdict, None)
                if sent:
                    pending[position] = (image, sent[0], 2, sent[1])
                continue
            pending[position] = (image, self._submit(job, journal, root, image, image['id'], first), 1, first)
        # fal works through many paintings in turn: allow 4 minutes each beyond the usual 20 minutes.
        deadline = self.clock() + max(self.deadline, 240 * total); failures = {}
        def done():
            return sum(1 for name in self.jobs.get(self.owner, job.id).steps if name.startswith('clip_'))
        while pending:
            for position, (image, handle, attempt, direction) in list(pending.items()):
                try:
                    if self.motion.status(handle) != 'COMPLETED':
                        continue
                    media = self.motion.download(self.motion.result(handle))
                except ProviderOutcomeUnknown:
                    failures[position] = failures.get(position, 0) + 1  # Read-only polling may be repeated.
                    if failures[position] >= self.read_failures:
                        raise
                    continue
                body = media.get('bytes')
                require(isinstance(body, bytes) and body and sha(body) == media.get('sha256'), 'Downloaded clip changed.')
                ref = self.objects.put(self.owner, job.id, f'clip-{position}' + ('' if attempt == 1 else '-again'), body, 'video/mp4')
                verdict = self._review(job, root, image, attempt, ref, direction)
                del pending[position]
                sent = self._decide(job, journal, root, image, attempt, verdict, handle['request_id'])
                if sent:  # A second attempt: give fal its own time to make it.
                    pending[position] = (image, sent[0], 2, sent[1]); failures.pop(position, None)
                    deadline = max(deadline, self.clock() + max(self.deadline, 240))
                count = done()
                self._progress(job, 35 + round(45 * count / total), f'Bringing your paintings to life ({count} of {total} ready)…')
            if pending:
                if self.clock() >= deadline:
                    raise LeanTimeout()
                count = done()
                self._progress(job, 35 + round(45 * count / total), f'Bringing your paintings to life ({count} of {total} ready)…')
                self.sleep(self.poll)
        steps = self.jobs.get(self.owner, job.id).steps
        folder = root / 'clips'; folder.mkdir(mode=0o700)
        clips = {}
        for image in inputs['images']:
            step = steps[f"clip_{image['position']}"]
            require(step['image_id'] == image['id'], 'Saved clip belongs to another painting.')
            clips[image['position']] = self.objects.save(self.owner, job.id, step['video'], folder / f"clip-{image['position']}.mp4")
        return clips


def _key_reader(secret_client, config, check, verify):
    def read(name):
        check(); verify()
        response = secret_client.access_secret_version(request={'name': config['secret_resources'][name] + '/versions/latest'}, retry=None, timeout=15)
        raw = response.payload.data
        require(isinstance(raw, bytes) and 8 <= len(raw) <= 512, 'Provider key is unavailable or malformed.')
        value = raw.decode('ascii')
        require(not any(c.isspace() for c in value), 'Provider key contains whitespace.')
        return value  # Never logged, stored or returned to a browser.
    return read


def build_pipeline(config, check, workspace, *, credential_bundle=None, sdk_factories=None, http_client_factory=None, output=None):
    from .cloud_storage import CloudUploadStore, CloudProviderResponseStore
    from .provider_execution import ElevenLabsHTTPTransport, FalQueueTransport
    from .workload_credentials import create_attached_credentials
    settings_ok = lean_settings(config); owner = owner_for(config)
    require(config['firestore']['database'] != '(default)' and settings_ok, 'Lean generation needs its dedicated database.')
    credentials = credential_bundle or create_attached_credentials(config, role='worker', activation_check=check, enabled=True)
    credentials.verify_identity()
    if sdk_factories is None:
        try:
            from google.cloud import firestore, storage, secretmanager
        except ImportError:
            raise RuntimeError('Pinned Google SDK runtime is missing; no provider request attempted.') from None
        sdk_factories = dict(firestore=firestore.Client, storage=storage.Client, secrets=secretmanager.SecretManagerServiceClient)
    target, db = config['target'], config['firestore']
    project, bucket = target['project_id'], target['bucket']
    storage_client = sdk_factories['storage'](project=project, credentials=credentials.credentials)
    firestore_client = sdk_factories['firestore'](project=project, database=db['database'], credentials=credentials.credentials)
    require(getattr(firestore_client, '_database_string', None) == f"projects/{project}/databases/{db['database']}",
            'SDK client must address exactly the configured named database.')
    keys = _key_reader(sdk_factories['secrets'](credentials=credentials.credentials), config, check, credentials.verify_identity)
    dbargs = dict(project_id=project, namespace=db['namespace'])
    return LeanPipeline(owner_id=owner, jobs=LeanJobStore(firestore_client, **dbargs),
        ledger_factory=lambda job_id: LeanLedger(firestore_client, **dbargs, owner_id=owner, job_id=job_id, budget=config['budget']),
        uploads=CloudUploadStore(storage_client, bucket=bucket), objects=LeanObjects(storage_client, bucket=bucket),
        response_factory=lambda job_id: CloudProviderResponseStore(storage_client, bucket=bucket, owner=Principal(owner), job_id=job_id),
        narration_transport=ElevenLabsHTTPTransport(lambda: keys('elevenlabs'), enabled=True, client_factory=http_client_factory,
                                                    timeout_seconds=180),  # A ~3,000-character story can take a minute or more.
        motion_transport=FalQueueTransport(lambda: keys('fal'), enabled=True, client_factory=http_client_factory),
        ffmpeg_version=config['runtime']['ffmpeg_version'], workspace=workspace, activation_check=check, output=output,
        placer=lambda **kw: place(project=project, token=credentials.token_reader, client_factory=http_client_factory, **kw),
        checker=lambda **kw: check_narration(project=project, token=credentials.token_reader, client_factory=http_client_factory, **kw),
        director=lambda **kw: motion_direction.choose(project=project, token=credentials.token_reader, client_factory=http_client_factory, **kw),
        reviewer=lambda **kw: motion_direction.review(project=project, token=credentials.token_reader, client_factory=http_client_factory, **kw))


def main(argv=None, *, environ=None):
    parser = argparse.ArgumentParser(description='Run one lean owner-only film from the signed setup bundle; never deploys.')
    parser.add_argument('--bootstrap-env', required=True); parser.add_argument('--reviewer-key-sha256', required=True)
    parser.add_argument('--lean-generation', action='store_true', help='Explicit opt-in to lean paid generation.')
    parser.add_argument('--job'); parser.add_argument('--workspace', type=Path, default=Path('/tmp/byron-lean'))
    parser.add_argument('--sdk-lock', type=Path, default=Path('/opt/byron-runtime/sdk-lock.json'))
    args = parser.parse_args(argv)
    values = os.environ if environ is None else environ
    try:
        require(args.lean_generation, 'Lean generation requires the explicit --lean-generation flag.')
        job_id = args.job or values.get('BYRON_LEAN_JOB_ID', '')
        require(bool(JOB_ID.fullmatch(job_id)), 'Explicit film reference required.')
        from .bootstrap_bundle import load_bootstrap_env
        from .worker_bootstrap import private_bytes, validate_runtime
        bundle = load_bootstrap_env(args.bootstrap_env, args.reviewer_key_sha256, environ=values, administration_only=True)
        config, plan = bundle['config'], bundle['processing_plan']
        check = lean_activation(config, plan, bundle['acceptance'], bundle['reviewer_public_key'])
        validate_runtime(config, private_bytes(args.sdk_lock, 128_000))
        pipeline = build_pipeline(config, check, args.workspace, output=plan['output'])
    except Exception as error:
        detail = ' '.join(str(error).split())[:300] or 'no detail given'
        parser.exit(2, f'Film worker did not start: {detail} (Code: {type(error).__name__} at {raised_at(error)}). Nothing was generated.\n')
    job = pipeline.run(job_id)
    print(json.dumps({'job_id': job_id, 'status': job.status}))
    return 0 if job.status == 'complete' else 1


if __name__ == '__main__':
    raise SystemExit(main())

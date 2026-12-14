"""Owner-only lean film routes matching the existing hosted creator contract.

POST /api/uploads (multipart `images`, Idempotency-Key) → {upload_id, images:[{id, position}]}
POST /api/jobs   JSON {script, images, voice_id, title_seconds} + Idempotency-Key → {id, status}
POST /api/jobs/{id}/stop → the film ends now and the studio is free for the next one
GET  /api/jobs/{id}, /api/jobs/{id}/video, /api/submissions/{key}, /api/creator-capabilities
GET  /api/studio/remaining (owner session + CSRF token) → what is left: spending limit, ElevenLabs, fal
Mutations require the owner session, exact Origin and session CSRF token (as admin.py).
"""
from dataclasses import asdict
import re
import secrets
import time

from fastapi import Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, StrictInt, StrictStr
from starlette.datastructures import UploadFile

from .elevenlabs_adapter import plan_requests
from .story_limits import STORY_MAX_CHARS, validate_story
from .spoken_text import prepare_story
from .hosted_control import (IdempotencyConflict, ImageSelection, JOB_ID, SAFE_ID, PrivateControlMiddleware, Submission, VerifiedImage,
                             digest, invoke, require)
from .hosted_uploads import KEY, MAX_IMAGE_BYTES, batch_fingerprint, prepare_image
from .lean_film import MAX_PAINTINGS, MIN_PAINTINGS, LeanBudgetExceeded, LeanBusy, cost_split, dollars, estimate_cents, retry_slots, MOTION_DIRECTION, freeze_inputs, narration_profile, over_budget_message

EXPIRED = 'The studio setup has expired. Ask the owner to renew it; nothing was started or charged.'


class LeanImageSelection(ImageSelection):
    """A chosen painting's place in the film: 1 up to the studio's painting limit (Films 10, Longs 20)."""
    position: StrictInt = Field(ge=1, le=MAX_PAINTINGS)


class LeanSubmission(Submission):
    """The hosted submission shape with the studio's generous story length (see story_limits)."""
    script: StrictStr = Field(min_length=1, max_length=STORY_MAX_CHARS)
    title_seconds: StrictInt = Field(default=2, ge=0, le=5)  # Silent opening title card; 0 = none.
    byline: StrictStr = Field(default='', max_length=80)  # The card's small gold line; empty = "Lord Byron".
    images: list[LeanImageSelection] = Field(min_length=MIN_PAINTINGS, max_length=MAX_PAINTINGS)


def install_lean_routes(app, *, access, owner_id, config, settings, jobs, ledger_factory, budget_reader, uploads,
                        objects, library, starter, check, release_sha256, setup_expires_at=None, balance_reader=None):
    """Mount before the static web assets. Every dependency is explicitly injected."""
    require(callable(check) and callable(starter) and callable(ledger_factory) and callable(budget_reader)
            and isinstance(release_sha256, str) and re.fullmatch(r'[0-9a-f]{64}', release_sha256), 'Explicit lean adapters required.')
    budget = config['budget']
    app.add_middleware(PrivateControlMiddleware, upload_enabled=True)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        if request.url.path not in {'/api/jobs', '/api/uploads'}:
            from fastapi.exception_handlers import request_validation_exception_handler
            return await request_validation_exception_handler(request, error)  # Admin routes unchanged.
        # Never echo the script or upload metadata back.
        message = ('The request contains invalid Unicode. Paste valid text; nothing was submitted.'
                   if any(item.get('type') == 'string_unicode' for item in error.errors()) else
                   f'Check the story and the {MIN_PAINTINGS} to {MAX_PAINTINGS} numbered paintings. Nothing was submitted.')
        return JSONResponse({'detail': message}, status_code=422)

    async def owner(request):
        try:
            require(await invoke(check) is True, EXPIRED)
        except Exception:
            raise HTTPException(503, EXPIRED) from None
        session = await access.authorize(request)  # 401 without session; 403 on Origin/CSRF mismatch.
        if session.principal.subject != owner_id:
            raise HTTPException(403, 'Only the studio owner can make films here.')
        return session

    def owned(job_id):
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise HTTPException(404, 'Film not found.')
        try:
            job = jobs.get(owner_id, job_id)
        except Exception:
            raise HTTPException(503, 'This film needs the owner to check it. Nothing was retried.') from None
        if job is None:
            raise HTTPException(404, 'Film not found.')
        return job

    @app.get('/api/health')
    def health():
        return {'ready': True, 'mode': 'hosted', 'live_release': True, 'lean_generation': True}

    @app.get('/api/creator-capabilities')
    async def capabilities(request: Request):
        session = await owner(request)
        return dict(enabled=True, render_ready=True, mode='hosted', protocol_version=1, csrf_token=session.csrf_token,
                    live_release=True, synthetic_fixture=False, runtime_release_sha256=release_sha256,
                    lean_generation=True, administration_only=False,
                    setup_expires_at=setup_expires_at)  # The page reminds the owner to renew before this.

    @app.get('/api/studio/remaining')
    async def remaining(request: Request):
        """Owner-only read: what is left of the studio spending limit, ElevenLabs credits and the fal balance.

        A GET that makes outbound provider calls, so it also requires the session CSRF token and refuses
        cross-site requests. Each row has its own state; one failing never fails the others.
        """
        session = await owner(request)
        token = request.headers.get('x-csrf-token', '')
        origin = request.headers.get('origin')
        if (request.headers.get('sec-fetch-site') == 'cross-site' or (origin is not None and origin != config['identity']['origin'])
                or not token.isascii() or not secrets.compare_digest(token, session.csrf_token)):
            raise HTTPException(403, 'Reload the studio page before trying again.')
        total = budget['approved_total_cap_cents']
        try:
            left = await run_in_threadpool(budget_reader)
            require(type(left) is int and 0 <= left <= total, 'Budget record needs review.')
            studio = {'state': 'available', 'left_cents': left, 'total_cents': total}
        except Exception:
            studio = {'state': 'unavailable', 'total_cents': total}
        from .provider_balances import not_set_up, unavailable
        providers = {'elevenlabs': not_set_up(), 'fal': not_set_up(), 'checked_at': int(time.time())}
        if balance_reader is not None:
            try:
                result = await invoke(balance_reader)
                require(isinstance(result, dict) and set(result) == {'elevenlabs', 'fal', 'checked_at'}, 'Unexpected balances.')
                providers = result
            except Exception:
                providers = {'elevenlabs': unavailable(), 'fal': unavailable(), 'checked_at': int(time.time())}
        return {'studio': studio, **providers}

    @app.post('/api/uploads', status_code=201)
    async def upload(request: Request):
        session = await owner(request)  # Before parsing any uploaded bytes.
        key = request.headers.get('idempotency-key', '')
        if not KEY.fullmatch(key):
            raise HTTPException(422, 'A stable random Idempotency-Key is required.')
        try:
            async with request.form(max_files=MAX_PAINTINGS, max_fields=0) as form:
                files = form.getlist('images')
                if not MIN_PAINTINGS <= len(files) <= MAX_PAINTINGS or len(form.multi_items()) != len(files) or not all(isinstance(x, UploadFile) for x in files):
                    raise HTTPException(422, f'Upload {MIN_PAINTINGS} to {MAX_PAINTINGS} ordered paintings only.')
                prepared = [await invoke(prepare_image, await file.read(MAX_IMAGE_BYTES + 1), file.content_type) for file in files]
            fingerprint = batch_fingerprint(prepared)
            try:
                upload_id, records = await invoke(uploads.commit_batch, session.principal, key, fingerprint, tuple(prepared))
                require(isinstance(upload_id, str) and bool(SAFE_ID.fullmatch(upload_id)) and len(records) == len(prepared)
                        and len({r.id for r in records}) == len(records), 'Upload receipt changed.')
                for record, expected in zip(records, prepared):
                    require(isinstance(record, VerifiedImage), 'Upload receipt changed.')
                    record.validate(session.principal, record.id)
                    require((record.sha256, record.byte_count, record.content_type, record.width, record.height)
                            == (expected.sha256, len(expected.data), expected.content_type, expected.width, expected.height), 'Upload receipt changed.')
            except IdempotencyConflict:
                raise HTTPException(409, 'This upload key already belongs to different paintings.') from None
            except Exception:
                raise HTTPException(503, 'Upload could not be confirmed. Do not submit again; ask the owner to check it.') from None
            return dict(upload_id=upload_id, images=[dict(id=r.id, position=i) for i, r in enumerate(records, 1)])
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(422, 'The paintings could not be read. Use still JPEG or PNG files.') from None

    def create(principal, key, body):
        selections = [item.model_dump() for item in body.images]
        if [x['position'] for x in selections] != list(range(1, len(selections) + 1)) or len({x['id'] for x in selections}) != len(selections):
            raise HTTPException(422, 'Use different paintings in their numbered order.')
        byline = ' '.join(body.byline.split())
        request = {'script': body.script, 'images': selections, 'voice_id': body.voice_id, 'title_seconds': body.title_seconds}
        request_hash = digest({**request, 'byline': byline} if byline else request)  # Unchanged for films without one.
        try:
            existing = jobs.find(owner_id, key)
        except Exception:
            raise HTTPException(503, 'This submission needs the owner to check it. Nothing was resubmitted.') from None
        if existing is not None:
            if existing.request_sha256 != request_hash:
                raise HTTPException(409, 'This submission key already belongs to a different film.')
            return {'id': existing.id, 'status': existing.status, 'reused': True}
        try:
            validate_story(body.script)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            text, _ = prepare_story(body.script)  # Title and web links are never read aloud or captioned.
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            voices = library.read()
        except Exception:
            raise HTTPException(503, 'Saved voices could not be loaded. Please try again.') from None
        voice = next((v for v in voices['voices'] if v['id'] == (body.voice_id or voices['default_voice_id'])), None)
        if voice is None:
            raise HTTPException(422, 'Choose one of the saved narrator voices.')
        images = []
        for selection in selections:
            try:
                record = uploads.resolve(principal, selection['id'])
                require(isinstance(record, VerifiedImage), 'Invalid painting.')
                record.validate(principal, selection['id'])
            except Exception:
                raise HTTPException(404, 'A saved painting could not be found. Please upload the paintings again.') from None
            images.append({**asdict(record), 'position': selection['position']})
        try:
            profile = narration_profile(config, voice['id'])
            requests = plan_requests(text, profile)  # Exact full text; never shortened or rewritten.
        except ValueError:
            raise HTTPException(422, 'The story cannot be narrated as written. Nothing was started.') from None
        try:
            estimate = estimate_cents(requests, len(images), settings, budget)
            remaining = budget_reader()
        except LeanBudgetExceeded as exc:
            raise HTTPException(402, str(exc)) from None
        except Exception:
            raise HTTPException(503, 'The spending limit could not be checked. Nothing was started.') from None
        if estimate > remaining:
            raise HTTPException(402, over_budget_message(estimate, remaining, cost_split(requests, len(images), settings)))
        # Second attempts for clips that do not look real: reserved only where they fit (never refuses a film).
        retries = retry_slots(len(images), requests, settings, budget, remaining) if MOTION_DIRECTION else 0
        build = lambda job_id: freeze_inputs(owner_id=owner_id, job_id=job_id, script=body.script, narrated_text=text, images=images,
            voice=voice, profile=profile, requests=requests, settings=settings, budget=budget, request_sha256=request_hash,
            title_seconds=body.title_seconds, byline=byline, retries=retries)
        try:
            job, created = jobs.reserve(owner_id, key, request_hash, build)
        except IdempotencyConflict:
            raise HTTPException(409, 'This submission key already belongs to a different film.') from None
        except LeanBusy as exc:
            raise HTTPException(423, str(exc)) from None  # A definite refusal: nothing reserved or started.
        except Exception:
            raise HTTPException(503, 'The film could not be saved. Ask the owner to check this reference; do not submit again.') from None
        if not created:
            return {'id': job.id, 'status': job.status, 'reused': True}
        inputs = job.inputs
        try:
            ledger_factory(job.id).fund(inputs['plan_id'], inputs['plan_sha256'], inputs['allocations'])
        except LeanBudgetExceeded as exc:
            try:
                jobs.fail(owner_id, job.id, str(exc))
            finally:
                raise HTTPException(402, str(exc)) from None
        except Exception:
            pass  # Unknown commit: the worker re-funds idempotently before any paid call.
        if jobs.claim_start(owner_id, job.id):
            try:
                check()
                job = jobs.record_start(owner_id, job.id, starter(job.id))
            except Exception:
                job = jobs.start_uncertain(owner_id, job.id)  # Never started a second time automatically.
        return {'id': job.id, 'status': job.status, 'reused': False}

    @app.post('/api/jobs', status_code=202)
    async def submit(request: Request, body: LeanSubmission, idempotency_key: str | None = Header(default=None)):
        session = await owner(request)
        if not isinstance(idempotency_key, str) or not KEY.fullmatch(idempotency_key):
            raise HTTPException(422, 'A stable, random Idempotency-Key is required.')
        return await run_in_threadpool(create, session.principal, idempotency_key, body)

    @app.get('/api/jobs/{job_id}')
    async def status(request: Request, job_id: str):
        await owner(request)
        job = await run_in_threadpool(owned, job_id)
        return job.public(now=time.time())  # A silently stopped film is reported as stopped, not waiting.

    @app.post('/api/jobs/{job_id}/stop')
    async def stop(request: Request, job_id: str):
        await owner(request)  # Owner session, exact Origin and CSRF token, like every other change.
        job = await run_in_threadpool(owned, job_id)
        if job.status == 'complete':
            raise HTTPException(409, 'This film has already finished, so there is nothing to stop.')
        try:
            job = await run_in_threadpool(jobs.stop, owner_id, job.id)
        except Exception:
            raise HTTPException(503, 'The film could not be stopped just now. Try Stop again in a moment.') from None
        return job.public(now=time.time())

    @app.get('/api/submissions/{key}')
    async def recover(request: Request, key: str):
        await owner(request)
        if not KEY.fullmatch(key):
            raise HTTPException(422, 'Use the saved submission reference.')
        try:
            job = await run_in_threadpool(jobs.find, owner_id, key)
        except Exception:
            raise HTTPException(503, 'Submission recovery needs the owner to check it. Nothing was retried.') from None
        if job is None:
            raise HTTPException(404, 'No film is saved for this reference yet. Keep it; do not submit again.')
        return {'id': job.id, 'status': job.status}

    @app.get('/api/jobs/{job_id}/video')
    async def video(request: Request, job_id: str):
        await owner(request)
        job = await run_in_threadpool(owned, job_id)
        if job.status != 'complete':
            raise HTTPException(409, 'This film is not finished yet.')
        ref = job.result['video']
        try:
            stream = await run_in_threadpool(objects.open, owner_id, job.id, ref)  # Bytes and hash verified first.
        except Exception:
            raise HTTPException(503, 'The finished film could not be verified. No download was released.') from None
        def chunks():
            try:
                while chunk := stream.read(1024 * 1024):
                    yield chunk
            finally:
                stream.close()
        # No Content-Length: a chunked stream is not subject to Cloud Run's 32 MiB HTTP/1 response
        # limit, which a full-length film (~66 MB for 3.5 minutes) exceeds.
        return StreamingResponse(chunks(), media_type='video/mp4', headers={
            'Content-Disposition': 'attachment; filename="byron-film.mp4"', 'Cache-Control': 'private, no-store',
            'X-Content-Type-Options': 'nosniff'})


def install_lean_generation(app, *, parts, bindings, settings, transaction_runner=None):
    """Concrete adapters from the signed setup bindings (no new credentials or SDKs)."""
    from .cloud_storage import CloudUploadStore
    from .hosted_control import Principal
    from .hosted_uploads import CreatorAccess, CreatorSession
    from .lean_film import LeanBudget, LeanJobStore, LeanLedger, LeanObjects, LeanStarter, owner_for
    from .provider_balances import ProviderBalances, billing_resources
    from .worker_binding import HttpxCloudRunTransport
    config = parts.config; target = config['target']
    owner_id = owner_for(config)
    require(parts.owners == [owner_id], 'Lean generation owner differs from the setup owner.')
    dbargs = dict(project_id=target['project_id'], namespace=config['firestore']['namespace'], transaction_runner=transaction_runner)
    def session(request):
        value = parts.admin_session(request)
        return CreatorSession(Principal(value.subject), value.csrf_token)
    budget_view = LeanBudget(bindings.firestore_client, **dbargs)
    install_lean_routes(app, access=CreatorAccess(session, config['identity']['origin']), owner_id=owner_id, config=config,
        settings=settings, jobs=LeanJobStore(bindings.firestore_client, **dbargs),
        ledger_factory=lambda job_id: LeanLedger(bindings.firestore_client, **dbargs, owner_id=owner_id, job_id=job_id, budget=config['budget']),
        budget_reader=lambda: budget_view.remaining_cents(config['budget']),
        uploads=CloudUploadStore(bindings.storage_client, bucket=target['bucket']),
        objects=LeanObjects(bindings.storage_client, bucket=target['bucket']), library=parts.library,
        starter=LeanStarter(target, HttpxCloudRunTransport(bindings.workload_token_reader)),
        check=parts.check, release_sha256=parts.release_sha256, setup_expires_at=getattr(parts, 'setup_expires_at', None),
        # Separate billing-only keys; their names derive from the signed secret names, so the signed config is unchanged.
        balance_reader=ProviderBalances(bindings.secret_client, billing_resources(config['secret_resources'])))

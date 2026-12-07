# Longs (longs.badmaddangerous.com): the landscape studio

Longs is Films in 16:9 for standard YouTube. It is the **same code and the same build image**,
run as a second website and film maker. Only the settings differ, and they are signed with the same
owner key, so there is still one key for everything.

| | Films (Shorts) | Longs (YouTube) |
|---|---|---|
| Address | films.badmaddangerous.com | longs.badmaddangerous.com |
| Frame | 1080 × 1920 (9:16) | 1920 × 1080 (16:9) |
| Website (Cloud Run service) | `byron-studio` | `byron-longs` |
| Film maker (Cloud Run job) | `byron-renderer` | `byron-renderer-longs` |
| Settings secret | `byron-service-bootstrap` | `byron-longs-bootstrap` |
| Film list, voices list, sign-ins | its own | its own |
| Owner key, image, accounts, ElevenLabs/fal keys, motion prompt, limits per film | shared | shared |

Everything else is identical: ElevenLabs narration, the listen-back check, fal moving paintings,
Gemini choosing when each painting appears, captions, fades and the title card. Use **landscape
paintings**: a 16:9 painting fills the frame; anything else is shown whole on charcoal (never cut).

## Setting it up (once)

1. **Build.** Release the commit that contains Longs as usual (hosted/RELEASING.md steps 1-3) and note
   the new image digest. Films does not need to move to it yet.
2. **Longs settings.** From the current Films settings (latest `byron-service-bootstrap` version):

       python scripts/renew_owner_setup.py --bundle settings.json --private-key <current key> --longs --sdk-lock review/sdk-lock.json --out longs-settings.json
       python scripts/check_release.py --settings longs-settings.json --review-dir review --pin <current fingerprint>

   Continue only on READY. (Leave out `--sdk-lock` if check_release says READY without it.)
3. **Cloud pieces.** Open Cloud Shell (console.cloud.google.com, the `>_` button), upload
   `longs-settings.json`, then:

       git clone https://github.com/amircmahtani-design/byronvideos && cd byronvideos
       python3 scripts/setup_longs_cloud.py --settings ../longs-settings.json --image <new image digest>

   It reads Films (never changes it), creates the `byron-longs-bootstrap` secret, copies the film maker
   and the website with the Longs settings and new image, copies their permissions, and maps the address.
   Delete `longs-settings.json` from Cloud Shell afterwards.
4. **DNS (GoDaddy).** Add a CNAME record: name `longs`, value `ghs.googlehosted.com`. The certificate
   follows by itself within about 15-60 minutes.
5. **Google sign-in.** Google Cloud > APIs & Services > Credentials > the studio's OAuth client:
   add `https://longs.badmaddangerous.com` to Authorised JavaScript origins and
   `https://longs.badmaddangerous.com/auth/callback` to Authorised redirect URIs. Save.
6. **First visit.** Sign in at https://longs.badmaddangerous.com, open Administrator and add the
   narrator voices again (Longs keeps its own list). Then make a short test film.

## Releasing later

Longs follows hosted/RELEASING.md exactly like Films, with its own names: the same new image and
fingerprint, and a new version of `byron-longs-bootstrap` whenever its settings are re-signed
(re-sign `longs-settings.json` itself; never run `--longs` again on it). Website first, then film maker.
When Films is re-signed for a new build's software list, re-sign Longs the same way.

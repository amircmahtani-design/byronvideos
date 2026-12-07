#!/usr/bin/env bash
# Release steps for the 7 Dec 2026 new-key + Longs setup, run in Cloud Shell from ~/longs:
#   bash byronvideos/scripts/longs_release.sh sign|films|longs|verify|cleanup
# Every step prints what it did and stops on the first problem.
set -euo pipefail
cd ~/longs
KEY=owner-2026-12-07.key
PIN=0c644cd1140da378e867abcfc1a871284488635aaccec1debe03c562f73125e4
source <(sed 's/^/export /' image.txt)   # IMAGE=…@sha256:…
S=byronvideos/scripts

case "${1:-}" in
sign)
  rm -f films-27.json longs-1.json
  python3 $S/renew_owner_setup.py --bundle films-newkey.json --private-key $KEY --sdk-lock review/sdk-lock.json \
    --film-limit 8 --out films-27.json
  python3 $S/renew_owner_setup.py --bundle films-27.json --private-key $KEY --longs --film-limit 15 --out longs-1.json
  for f in films-27 longs-1; do echo "== $f"; python3 $S/check_release.py --settings $f.json --review-dir review --pin $PIN; done
  ;;
films)
  V=$(gcloud secrets versions add byron-service-bootstrap --data-file films-27.json --format='value(name)' | awk -F/ '{print $NF}')
  echo "Films settings saved as version $V"
  python3 $S/point_studio.py --studio films --image "$IMAGE" --settings-version "$V" --pin $PIN
  ;;
longs)
  python3 $S/setup_longs_cloud.py --settings longs-1.json --image "$IMAGE"
  python3 $S/point_studio.py --studio longs --image "$IMAGE" --settings-version 1 --pin $PIN
  ;;
verify)
  for h in films.badmaddangerous.com longs.badmaddangerous.com; do
    echo "== $h"; curl -s -o /dev/null -w '%{http_code} %{ssl_verify_result}\n' "https://$h/" || echo "not reachable yet"
  done
  for u in $(gcloud run services list --region europe-west1 --format='value(status.url)' | grep -E 'byron-(studio|longs)'); do
    echo "== $u"; curl -s "$u/" | grep -o '<title>[^<]*' ; curl -s -o /dev/null -w 'longs-icon %{http_code}\n' "$u/longs-icon.svg"
  done
  gcloud beta run domain-mappings describe --domain longs.badmaddangerous.com --region europe-west1 \
    --format='value(status.conditions)' || true
  ;;
cleanup)
  shred -u $KEY films-settings.json films-newkey.json films-27.json longs-1.json 2>/dev/null || true
  ls -la ~/longs
  ;;
*) echo "Use: sign | films | longs | verify | cleanup"; exit 2;;
esac

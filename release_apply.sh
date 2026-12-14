#!/bin/bash
# Re-sign Films and Longs settings for the story-title build with the CURRENT owner key, check, then release
# both studios (website first, then film maker). Usage: bash release_apply.sh [key file; default Secret Manager byron-owner-key]
KEY="$1"
if [ -z "$KEY" ]; then  # Default: the owner key kept in Secret Manager; a temporary copy is shredded on exit.
  KEY=$(mktemp); trap 'shred -u "$KEY" 2>/dev/null' EXIT
  gcloud secrets versions access latest --secret byron-owner-key > "$KEY" || { echo "Could not read byron-owner-key."; exit 1; }
fi
[ -s "$KEY" ] || { echo "No owner key."; exit 1; }
cd ~/byron-release || exit 1
PY=~/.byronvenv/bin/python
IMAGE=$(gcloud artifacts docker images describe europe-west1-docker.pkg.dev/badmad-dangerous/byron-studio/byron-studio:1496204ccb66526b5dcb12320a0916fbaed2a5da --format='value(image_summary.fully_qualified_digest)')
PIN=$(gcloud run services describe byron-studio --region europe-west1 --format=json | python3 -c "import json,sys;a=json.load(sys.stdin)['spec']['template']['spec']['containers'][0]['args'];print(a[a.index('--reviewer-key-sha256')+1])")
echo "Image $IMAGE"; echo "Key fingerprint $PIN"
STAMP=$(date +%Y%m%d%H%M%S)
for PAIR in films:byron-service-bootstrap longs:byron-longs-bootstrap; do
  STUDIO=${PAIR%%:*}; SECRET=${PAIR#*:}; NEW=~/$STUDIO-settings-$STAMP.json
  echo; echo "===== $STUDIO: re-signing"
  $PY scripts/renew_owner_setup.py --bundle ~/$SECRET.json --private-key "$KEY" --sdk-lock review/sdk-lock.json --out $NEW || exit 1
  $PY scripts/check_release.py --settings $NEW --review-dir review --pin $PIN || { echo "$STUDIO not READY. Nothing was changed for it."; exit 1; }
done
for PAIR in films:byron-service-bootstrap longs:byron-longs-bootstrap; do
  STUDIO=${PAIR%%:*}; SECRET=${PAIR#*:}; NEW=~/$STUDIO-settings-$STAMP.json
  echo; echo "===== $STUDIO: saving settings and releasing"
  V=$(gcloud secrets versions add $SECRET --data-file=$NEW --format='value(name)' | sed 's#.*/##') || exit 1
  echo "$SECRET new version $V"
  python3 scripts/point_studio.py --studio $STUDIO --image "$IMAGE" --settings-version $V --pin $PIN || exit 1
done
echo; echo "ALL DONE: Films and Longs released."

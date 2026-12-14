#!/bin/bash
# Cloud Shell: re-sign the Films and Longs settings for one published build with the CURRENT owner key, check both,
# then release both studios (website first, then film maker). hosted/RELEASING.md steps 4-8 in one go.
#   bash scripts/release_both.sh <released commit> [owner key file; default: Secret Manager byron-owner-key]
# Needs ~/public-runtime-candidate-review.zip: that commit's "public-runtime-candidate-review" artifact (Cloud Shell > Upload).
COMMIT="$1"; KEY="$2"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "Give the full 40-character commit of the candidate branch being released."; exit 1; }
rm -rf ~/byron-release && git clone -q --depth 1 -b candidate/private-studio-v9-20261027 https://github.com/amircmahtani-design/byronvideos ~/byron-release || exit 1
[ "$(git -C ~/byron-release rev-parse HEAD)" = "$COMMIT" ] || { echo "The candidate branch is not at $COMMIT."; exit 1; }
[ -x ~/.byronvenv/bin/python ] || python3 -m venv ~/.byronvenv
~/.byronvenv/bin/pip -q install -r ~/byron-release/requirements-test.txt 2>&1 | tail -1
mkdir -p ~/byron-release/review && unzip -oq ~/public-runtime-candidate-review.zip -d ~/byron-release/review || { echo "Upload the review zip first."; exit 1; }
for S in byron-service-bootstrap byron-longs-bootstrap; do
  V=$(gcloud secrets versions list $S --filter=state=enabled --sort-by=~createTime --limit=1 --format='value(name)')
  gcloud secrets versions access $V --secret $S > ~/$S.json || exit 1
done
if [ -z "$KEY" ]; then  # Default: the owner key kept in Secret Manager; a temporary copy is shredded on exit.
  KEY=$(mktemp); trap 'shred -u "$KEY" 2>/dev/null' EXIT
  gcloud secrets versions access latest --secret byron-owner-key > "$KEY" || { echo "Could not read byron-owner-key."; exit 1; }
fi
[ -s "$KEY" ] || { echo "No owner key."; exit 1; }
cd ~/byron-release || exit 1
PY=~/.byronvenv/bin/python
IMAGE=$(gcloud artifacts docker images describe europe-west1-docker.pkg.dev/badmad-dangerous/byron-studio/byron-studio:$COMMIT --format='value(image_summary.fully_qualified_digest)')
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

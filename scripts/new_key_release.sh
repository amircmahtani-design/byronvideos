#!/usr/bin/env bash
# Cloud Shell: new owner key kept permanently in ~/byron-owner-key, both studios re-signed for the build in
# ~/longs/image.txt (software list in ~/longs/review), released website-first, then checked.
#   bash new_key_release.sh            (creates the key only if ~/byron-owner-key/*.key does not exist yet)
set -euo pipefail
umask 077
cd ~/longs
source <(sed 's/^/export /' image.txt)
S=byronvideos/scripts
KEYDIR=~/byron-owner-key; mkdir -p $KEYDIR; chmod 700 $KEYDIR
KEY=$(ls $KEYDIR/*.key 2>/dev/null | tail -1 || true)
gcloud secrets versions access latest --secret byron-service-bootstrap > films-current.json
gcloud secrets versions access latest --secret byron-longs-bootstrap > longs-current.json
if [ -z "$KEY" ]; then
  KEY=$KEYDIR/owner-$(date +%Y-%m-%d).key
  OUT=$(python3 $S/renew_owner_setup.py --bundle films-current.json --private-key $KEY --create-key \
        --sdk-lock review/sdk-lock.json --out films-next.json)
else
  OUT=$(python3 $S/renew_owner_setup.py --bundle films-current.json --private-key $KEY \
        --sdk-lock review/sdk-lock.json --out films-next.json)
fi
echo "$OUT"
PIN=$(echo "$OUT" | grep -o 'reviewer-key-sha256 to [0-9a-f]\{64\}' | awk '{print $3}' || true)
[ -n "$PIN" ] || PIN=$(cat $KEYDIR/pin.txt)
echo "$PIN" > $KEYDIR/pin.txt
python3 $S/renew_owner_setup.py --bundle longs-current.json --private-key $KEY --sdk-lock review/sdk-lock.json --out longs-next.json
for f in films-next longs-next; do
  echo "== $f"; python3 $S/check_release.py --settings $f.json --review-dir review --pin $PIN | tail -1 | grep -q READY \
    || { python3 $S/check_release.py --settings $f.json --review-dir review --pin $PIN; exit 1; }
  echo READY
done
FV=$(gcloud secrets versions add byron-service-bootstrap --data-file films-next.json --format='value(name)' | awk -F/ '{print $NF}')
LV=$(gcloud secrets versions add byron-longs-bootstrap --data-file longs-next.json --format='value(name)' | awk -F/ '{print $NF}')
echo "Settings: Films v$FV, Longs v$LV"
python3 $S/point_studio.py --studio films --image "$IMAGE" --settings-version "$FV" --pin $PIN
python3 $S/point_studio.py --studio longs --image "$IMAGE" --settings-version "$LV" --pin $PIN
shred -u films-current.json longs-current.json films-next.json longs-next.json
echo "Key kept at $KEY (fingerprint ${PIN:0:12}…)"

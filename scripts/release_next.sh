#!/usr/bin/env bash
# Cloud Shell (~/longs): save films-next.json / longs-next.json as new settings versions and release both
# studios on the build in image.txt with the key fingerprint in ~/byron-owner-key/pin.txt.
set -euo pipefail
cd ~/longs
source <(sed 's/^/export /' image.txt)
PIN=$(cat ~/byron-owner-key/pin.txt)
FV=$(gcloud secrets versions add byron-service-bootstrap --data-file films-next.json --format='value(name)' | awk -F/ '{print $NF}')
LV=$(gcloud secrets versions add byron-longs-bootstrap --data-file longs-next.json --format='value(name)' | awk -F/ '{print $NF}')
echo "Settings saved: Films v$FV, Longs v$LV"
python3 byronvideos/scripts/point_studio.py --studio films --image "$IMAGE" --settings-version "$FV" --pin "$PIN"
python3 byronvideos/scripts/point_studio.py --studio longs --image "$IMAGE" --settings-version "$LV" --pin "$PIN"
shred -u films-next.json longs-next.json films-current.json longs-current.json 2>/dev/null || true

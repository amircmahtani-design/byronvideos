#!/bin/bash
# Read-only: checks the new build against the current Films and Longs settings and shows what each studio runs now.
cd ~ && rm -rf byron-release && git clone -q --depth 1 -b candidate/private-studio-v9-20261027 https://github.com/amircmahtani-design/byronvideos byron-release && cd byron-release || exit 1
echo "Code: $(git log --oneline -1)"
[ -x ~/.byronvenv/bin/python ] || python3 -m venv ~/.byronvenv
~/.byronvenv/bin/pip -q install -r requirements-test.txt 2>&1 | tail -1
mkdir -p review && unzip -oq ~/public-runtime-candidate-review.zip -d review || { echo "zip missing"; exit 1; }
PIN=0c644cd1140da378e867abcfc1a871284488635aaccec1debe03c562f73125e4
for S in byron-service-bootstrap byron-longs-bootstrap; do
  V=$(gcloud secrets versions list $S --filter=state=enabled --sort-by=~createTime --limit=1 --format='value(name)')
  echo "== $S latest version $V"
  gcloud secrets versions access $V --secret $S > ~/$S.json && ~/.byronvenv/bin/python scripts/check_release.py --settings ~/$S.json --review-dir review --pin $PIN
done
for X in "services byron-studio" "jobs byron-renderer" "services byron-longs" "jobs byron-renderer-longs"; do
  printf "== %-28s" "$X"
  gcloud run $X describe --region europe-west1 --format=json | python3 -c "import json,sys;d=json.load(sys.stdin);s=d['spec']['template']['spec'];s=s.get('template',{}).get('spec',s);c=s['containers'][0];a=c.get('args',[]);print(c['image'].split('@')[-1][:19],'settings',[e['valueFrom']['secretKeyRef']['key'] for e in c.get('env',[]) if 'valueFrom' in e],'key',a[a.index('--reviewer-key-sha256')+1][:12] if '--reviewer-key-sha256' in a else None)"
done
echo "== new image"; gcloud artifacts docker images describe europe-west1-docker.pkg.dev/badmad-dangerous/byron-studio/byron-studio:1496204ccb66526b5dcb12320a0916fbaed2a5da --format='value(image_summary.fully_qualified_digest)'

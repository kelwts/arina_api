#!/bin/bash
set -euo pipefail
# Update only the separately installed EDU API. No firewall or existing nginx changes.
cd /opt/edu-passenger
test -f .admin-settings.json
.venv/bin/pip install --disable-pip-version-check -r requirements.txt
python3 - <<'PY'
from pathlib import Path
import json,sqlite3,time
settings=json.loads(Path('.admin-settings.json').read_text())
path=Path('/etc/edu-passenger.env')
text=path.read_text()
values=dict(line.split('=',1) for line in text.splitlines() if '=' in line)
backup=Path('backups')/('admin-'+str(int(time.time())))
backup.mkdir(parents=True,mode=0o700)
(backup/'edu-passenger.env').write_text(text);(backup/'edu-passenger.env').chmod(0o600)
database=values.get('EDU_DB_PATH')
if database and Path(database).exists():
 with sqlite3.connect(database) as source,sqlite3.connect(backup/'orders.sqlite3') as dest:source.backup(dest)
 (backup/'orders.sqlite3').chmod(0o600)
for key,value in settings.items():
 if key=='EDU_ADMIN_PASSWORD_HASH' and key in values:continue
 values[key]=value
path.write_text(''.join(k+'='+v+'\n' for k,v in values.items()));path.chmod(0o600)
Path('.admin-settings.json').unlink()
PY
systemctl restart edu-passenger.service
systemctl start edu-passenger-tls.service
curl --fail --silent --show-error --retry 10 --retry-delay 1 --retry-all-errors https://admin.podslux.ru:8443/health

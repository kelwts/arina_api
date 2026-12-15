#!/bin/bash
set -euo pipefail
# Separate service; does not change existing nginx/taxi or port 443.
cd /opt/edu-passenger
test -f /etc/letsencrypt/live/admin.podslux.ru/fullchain.pem
id edu-passenger >/dev/null 2>&1 || useradd --system --home /var/lib/edu-passenger --shell /usr/sbin/nologin edu-passenger
install -d -m 700 -o edu-passenger -g edu-passenger /var/lib/edu-passenger
install -d -m 755 /var/lib/edu-passenger-nginx
python3 -m venv .venv
.venv/bin/pip install --disable-pip-version-check -r requirements.txt
python3 - <<'PY'
from pathlib import Path
import secrets
p=Path('/etc/edu-passenger.env')
if not p.exists():
 p.write_text('EDU_DB_PATH=/var/lib/edu-passenger/orders.sqlite3\nEDU_PRICING_PATH=/var/lib/edu-passenger/pricing.json\nEDU_OPERATOR_TOKEN='+secrets.token_urlsafe(48)+'\nEDU_CORS_ORIGINS=http://127.0.0.1:8765,http://localhost:8765\n')
 p.chmod(0o600)
PY
cat > /etc/systemd/system/edu-passenger.service <<'UNIT'
[Unit]
Description=EDU passenger order API
After=network.target
[Service]
User=edu-passenger
Group=edu-passenger
WorkingDirectory=/opt/edu-passenger
EnvironmentFile=/etc/edu-passenger.env
ExecStart=/opt/edu-passenger/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8091 --workers 1 --no-proxy-headers
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/edu-passenger
MemoryMax=256M
[Install]
WantedBy=multi-user.target
UNIT
cat > /opt/edu-passenger/nginx.conf <<'NGINX'
user www-data;
worker_processes 1;
pid /run/edu-passenger-nginx.pid;
error_log /var/log/edu-passenger-nginx-error.log;
events { worker_connections 256; }
http {
    include /etc/nginx/mime.types;
    server_tokens off;
    client_max_body_size 512k;
    client_body_temp_path /var/lib/edu-passenger-nginx/body;
    proxy_temp_path /var/lib/edu-passenger-nginx/proxy;
    limit_req_zone $binary_remote_addr zone=edu_api:10m rate=10r/s;
    limit_req_zone $binary_remote_addr zone=edu_sessions:1m rate=5r/m;
    limit_req_status 429;
    access_log /var/log/edu-passenger-nginx-access.log;
    server {
        listen 8443 ssl;
        server_name admin.podslux.ru;
        ssl_certificate /etc/letsencrypt/live/admin.podslux.ru/fullchain.pem;
        ssl_certificate_key /etc/letsencrypt/live/admin.podslux.ru/privkey.pem;
        ssl_protocols TLSv1.2 TLSv1.3;
        add_header X-Content-Type-Options nosniff always;
        location = /v1/sessions {
            limit_req zone=edu_sessions burst=3 nodelay;
            proxy_pass http://127.0.0.1:8091;
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto https;
        }
        location / {
            limit_req zone=edu_api burst=30 nodelay;
            proxy_pass http://127.0.0.1:8091;
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto https;
        }
    }
}
NGINX
/usr/sbin/nginx -t -c /opt/edu-passenger/nginx.conf -p /var/lib/edu-passenger-nginx/
cat > /etc/systemd/system/edu-passenger-tls.service <<'UNIT'
[Unit]
Description=EDU separate HTTPS ingress
After=network.target edu-passenger.service
Requires=edu-passenger.service
[Service]
Type=forking
PIDFile=/run/edu-passenger-nginx.pid
ExecStart=/usr/sbin/nginx -c /opt/edu-passenger/nginx.conf -p /var/lib/edu-passenger-nginx/
ExecReload=/bin/kill -HUP $MAINPID
ExecStop=/bin/kill -QUIT $MAINPID
Restart=on-failure
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/logrotate.d/edu-passenger <<'LOG'
/var/log/edu-passenger-nginx-*.log {
    weekly
    rotate 4
    compress
    missingok
    notifempty
    sharedscripts
    postrotate
        systemctl reload edu-passenger-tls.service >/dev/null 2>&1 || true
    endscript
}
LOG
install -d /etc/letsencrypt/renewal-hooks/deploy
cat > /etc/letsencrypt/renewal-hooks/deploy/edu-passenger-reload <<'HOOK'
#!/bin/sh
systemctl is-active --quiet edu-passenger-tls.service && systemctl reload edu-passenger-tls.service
HOOK
chmod 755 /etc/letsencrypt/renewal-hooks/deploy/edu-passenger-reload
systemctl daemon-reload
systemctl enable --now edu-passenger.service edu-passenger-tls.service
ufw allow 8443/tcp comment 'EDU passenger HTTPS API'
curl --fail --silent --show-error --retry 10 --retry-delay 1 --retry-all-errors https://admin.podslux.ru:8443/health

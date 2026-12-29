# Native Linux deployment

Use Python 3.12, a dedicated non-root `jobcrm` account, Gunicorn, local SQLite,
and an HTTPS reverse proxy. These commands are examples for a Linux administrator;
adapt them to your distribution. Install Python 3.12 and its venv package using the host's
package manager.

## Files, environment and initial setup

Deploy a checkout/release at `/opt/jobcrm`, owned by a deployment administrator;
allow `jobcrm` to read code but not modify it. Create the service account and
persistent directories (adapt the account command for the distribution):

```bash
sudo useradd --system --home /var/lib/jobcrm --shell /usr/sbin/nologin jobcrm
sudo install -d -o jobcrm -g jobcrm -m 0700 /var/lib/jobcrm/{data,media,backups}
sudo install -d -o root -g jobcrm -m 0750 /etc/jobcrm
sudo install -o root -g jobcrm -m 0640 deploy/production.env.example /etc/jobcrm/jobcrm.env
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(64))'
```

Edit `/etc/jobcrm/jobcrm.env`: put the generated secret in SECRET_KEY, set real
hosts/origins, and keep DEBUG=False. The example paths match this unit. Use plain
KEY=value lines (no shell expansion, command substitution, or export prefix).
The example avoids credentials and is not usable until a real secret is set.
Root owns the file; only root/jobcrm may read it. Ordinary process environment
variables take precedence for the management wrapper, as in the application.
Use local storage for the live database; never NFS or SMB.

From `/opt/jobcrm`, as the deployment administrator:

```bash
sudo -u jobcrm /opt/jobcrm/.venv/bin/python /opt/jobcrm/scripts/manage_production.py --env-file /etc/jobcrm/jobcrm.env migrate
sudo -u jobcrm /opt/jobcrm/.venv/bin/python /opt/jobcrm/scripts/manage_production.py --env-file /etc/jobcrm/jobcrm.env createsuperuser
```

Collect static during deployment, before the read-only web service starts. Grant
the deployment user write access to `/opt/jobcrm/staticfiles`, or create that
directory owned by jobcrm for this operation, then make it read-only to jobcrm
once collection completes:

```bash
sudo install -d -o jobcrm -g jobcrm -m 0750 /opt/jobcrm/staticfiles
sudo -u jobcrm /opt/jobcrm/.venv/bin/python /opt/jobcrm/scripts/manage_production.py --env-file /etc/jobcrm/jobcrm.env collectstatic --noinput
sudo chown -R root:jobcrm /opt/jobcrm/staticfiles
sudo chmod -R g-w /opt/jobcrm/staticfiles
```

Do not run pip or Gunicorn as root. The administrator can install dependencies
under the release/deployment owner; the service account needs only read/execute
access. Each newly created user gets its workspace automatically.

## systemd and reverse proxy

```bash
sudo install -o root -g root -m 0644 deploy/jobcrm.service /etc/systemd/system/jobcrm.service
sudo systemctl daemon-reload
sudo systemctl enable --now jobcrm
sudo systemctl status jobcrm
sudo journalctl -u jobcrm -n 100 --no-pager
```

The unit starts after reboot, restarts on failure, and drains Gunicorn on stop.
`systemctl reload jobcrm` sends HUP for a graceful worker reload; after changing
unit/environment files, use `daemon-reload` if needed and `restart` so the master
receives its new environment. Run management commands with the wrapper above.
SQLite/media/backups live in `/var/lib/jobcrm`; code/static are read-only to the
service. If changing paths, also adjust WorkingDirectory, ExecStart, EnvironmentFile,
and ReadWritePaths in a systemd override; application source does not change.

See the [Docker guide's HTTPS proxy section](docker-deployment.md#https-proxy)
for the same loopback upstream and sanitized forwarding-header contract.
The native Gunicorn default binds to 127.0.0.1:8000. Never expose it directly to
the public internet. After configuring the trusted HTTPS proxy, explicitly set
TRUST_PROXY_HEADERS=True. WhiteNoise serves collected static; media must never
be served as public files. The health URL is `/health/` (Host must be allowed).

## Upgrades

1. Stop `jobcrm` and all other writers; wait for graceful drain.
2. Take and verify a [backup](backups.md) before replacing code or dependencies.
3. Deploy the new code, install pinned requirements in its venv, and run migrate
   through the production wrapper.
4. Recollect static as above. Retain the prior release and backup.
5. `sudo systemctl restart jobcrm`; check logs, health, login and a document.

Do not apply migrations during ordinary service startup. Do not automate
potentially destructive restores or schema rollbacks. See [settings](production-settings.md)
for all defaults. The reminder worker is separate; run
`manage_production.py ... notification_worker` under its own service if you use reminders.

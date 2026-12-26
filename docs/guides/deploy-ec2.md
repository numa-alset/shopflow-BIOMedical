# Automatic deployment to AWS EC2

Merging a PR into `staging` updates the server. No SSH and no `git pull` by hand (V2-38).

```mermaid
flowchart LR
    pr["PR merged<br/>into staging"] --> ci["CI: lint, tests,<br/>frontend, Docker"]
    ci -->|green| b["GitHub builds the image<br/>and the dashboard"]
    b -->|SSH| d["Server: dump DB, migrate,<br/>restart, health check"]
    d -->|unhealthy| r["Back to the<br/>previous version"]
```

The image is built by GitHub, because a free-tier instance has too little memory for it. The
job is `deploy` in `.github/workflows/ci.yml`; the server part is `deploy/deploy.sh`.

## What the server needs

The Docker Compose setup from [deploy-oracle-cloud.md](deploy-oracle-cloud.md) §3–6 (the steps
are the same on an Ubuntu EC2 instance):

- the repository cloned to `/srv/shopflow`, with a filled-in `.env`
- the login user in the `docker` group and allowed to use `sudo` without a password (EC2 default)
- the dashboard served from `/srv/shopflow-web`

Other paths work too, see the variables below.

## Set up once

**1. Create a key only for deployments** (on your laptop):

```bash
ssh-keygen -t ed25519 -f shopflow_deploy -N "" -C github-deploy
ssh -i <your-key>.pem ubuntu@<server> "cat >> ~/.ssh/authorized_keys" < shopflow_deploy.pub
ssh -i shopflow_deploy ubuntu@<server> docker ps      # must list the containers
```

**2. Read the server's host key:** `ssh-keyscan -t ed25519 <server>`

**3. Add the settings** in GitHub → repository → Settings → Secrets and variables → Actions:

| Tab | Name | Value |
| --- | --- | --- |
| Secrets | `EC2_SSH_KEY` | the whole content of the file `shopflow_deploy` (private key) |
| Variables | `EC2_HOST` | public IP or hostname, same as `<server>` above |
| Variables | `EC2_KNOWN_HOSTS` | the output line of step 2 |
| Variables | `EC2_USER` | only if not `ubuntu` (Amazon Linux: `ec2-user`) |
| Variables | `EC2_APP_DIR` | only if not `/srv/shopflow` |
| Variables | `EC2_WEB_DIR` | only if not `/srv/shopflow-web` |

The job is skipped while `EC2_HOST` is missing. Delete the variable to switch deployments off.

**4. Open SSH for GitHub:** in the instance's security group, allow port 22 from `0.0.0.0/0`.
GitHub's runners have no fixed address. Keep password login off (EC2 default), so only the keys work.

**5. Start it:** merge any PR into `staging`, or re-run the latest `staging` run in the Actions tab.

If the instance is stopped and started, its public IP changes: use an Elastic IP, or update
`EC2_HOST` and `EC2_KNOWN_HOSTS`.

## Every deployment

1. Loads the new image on the server.
2. Dumps the database to `~/shopflow-predeploy` (the last 5 are kept).
3. Runs the migrations while the old version is still running. If they fail, it stops here.
4. Restarts web, worker and beat, then waits for `/readyz`.
5. Not healthy after about 2.5 minutes: puts the previous version back and fails the job.
6. Updates the dashboard.

**Roll back by hand:** Actions → the last good `staging` run → *Re-run* the job
"Deploy staging (EC2)". Migrations are not reversed.

## Problems

| Message | Fix |
| --- | --- |
| `Connection timed out` | port 22 is closed for GitHub (step 4), or the IP changed |
| `Host key verification failed` | update `EC2_KNOWN_HOSTS` (step 2) |
| `Permission denied (publickey)` | wrong `EC2_USER`, or the public key is not on the server (step 1) |
| `local changes ... would be overwritten by checkout` | a file was edited on the server: `git -C /srv/shopflow status` |
| `APP_DIR ... does not exist` | set `EC2_APP_DIR` |

## Update by hand

Slow on a small instance, because the image is built on it:

```bash
cd /srv/shopflow && git checkout staging && git pull
export GIT_SHA=$(git rev-parse HEAD)
docker compose build
docker compose run --rm migrate
docker compose up -d
```

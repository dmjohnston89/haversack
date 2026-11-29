# Deploying Haversack on a NAS (UGOS Docker app)

Haversack runs as two containers from one image: `web` (the app) and `worker` (scans and
other long jobs). Your source shares are mounted read-only; the app writes only to its own
`haversack-data` volume.

You need: a Cloudflare account with Zero Trust, a tunnel that can reach the NAS, and the
published image `ghcr.io/<github-user>/haversack`.

## Steps

1. **Create the Cloudflare Access application.** In Cloudflare Zero Trust, add a self-hosted
   application for the hostname you will use. Add an Allow policy listing the emails of you
   (the owner) and of any friends who may view the library, for example
   `owner@example.com`. Write down two values: your **team domain**
   (`<team>.cloudflareaccess.com`) and the application's **AUD tag**.

2. **Find the share paths and a uid/gid.** You need the NAS host path of each of the two
   shares (your STL library, and the Haversack share that holds the `Consolidated` and
   `Import` folders; create an empty `Import` folder there if it does not exist yet),
   and the numeric uid and gid of a NAS user who can read both. Over SSH, `id <user>` prints
   the ids and `ls /volume*` shows the volumes and shares. Confirm each path in the UGOS
   file manager before you use it. The usual uid:gid is 1000:1000.

3. **Create the Project.** In the UGOS Docker app go to Project, then Create. Paste the
   contents of `deploy/compose.yaml` and replace every `CHANGE_ME` value:
   the image owner, the two share host paths, the uid and gid, the team domain, the AUD tag
   and the owner emails (comma-separated). These values stay on the NAS and are never
   committed anywhere. Also replace `CHANGE_ME_NAS_LAN_IP` on the `8081` port line with the
   NAS's LAN IP (for example `192.168.1.50`), so the owner port is published to your LAN
   only and not on every network interface. Leaving a `CHANGE_ME` value in place keeps the
   app locked: requests without a Cloudflare login get a 401, and with `CHANGE_ME` Access
   values every logged-in request gets a 503, never a pass. A `CHANGE_ME` owner email matches
   nobody, and a `CHANGE_ME_NAS_LAN_IP` makes Docker refuse to start the project (invalid
   IP), which is fail-closed. To turn the LAN port off entirely, delete that port line and
   the `HAVERSACK_LAN_OWNER_PORT` line. Start the project.

4. **Point the tunnel at the web port.** In the Cloudflare tunnel, set the public hostname's
   service to `http://<nas-lan-ip>:8080`, **never 8081**. Port 8081 is the owner-only LAN
   port: every request to it is trusted as the owner, with no Access check. Keep it on your
   LAN and do not expose it through the tunnel or your router.

5. **Run the first scan.** Start it from the Sources page in the web UI; the job is queued
   and the worker container runs it at low priority. Or open the **worker** container's
   terminal in the UGOS Docker app and run `ionice -c3 nice -n 10 haversack scan`. Do not
   run `haversack scan` in the web container: it would run inside the web process, under its
   small memory limit and without low priority.

6. **Back up.** Open the web container's terminal and run `haversack db backup`. The backup
   is written under `/data`, on the `haversack-data` volume.

7. **Update.** Pull the latest image, then rebuild or recreate the Project so both containers
   use it (a plain restart keeps the old image). Your data volume and `/data/haversack.toml` are kept.

## If your NAS user is not uid 1000

The data volume is owned by 1000:1000 when first created. If the NAS user that can read both
shares has another uid:gid, set that in `user:` and change the volume's owner once:

```
docker volume ls
docker run --rm -u 0 -v <volume-name>:/data ghcr.io/<github-user>/haversack:latest chown -R UID:GID /data
```

UGOS may prefix the volume name with the project name (for example `myproject_haversack-data`),
so take the exact name from `docker volume ls`. Replace `UID:GID` with your ids. The container
refuses to start until /data is writable by its user.

## First start

On first start the container copies a default config to `/data/haversack.toml` (the
read-only roots `nas`, `consolidated` and `import`). It never overwrites an existing file, so edits
you make there survive updates. If `/data` is not writable by the container user, the
container exits with `/data is not writable by uid N; use 1000:1000 or chown the volume`;
fix the `user:` value in the Project.

The web container is considered healthy when `/api/health` answers on 8080 (or 8081). The
worker starts only after that, so the two never race to migrate a new database.

## Import inbox

New downloads go in the `Import` folder of the Haversack share. Both services mount it
read-only with `CHANGE_ME_HAVERSACK_SHARE_HOST_PATH/Import:/sources/import:ro`, and it is the
`import` root in the default config. Every root of kind `import` is in the import inbox; the
default config also adds the `Downloads` folder of `consolidated` as an `[[inbox.scopes]]`
entry (`root` and `prefix`). After each hash job the worker queues a `group` job that groups
the scoped files into candidate models with suggestions. If you already have a
`/data/haversack.toml` from an earlier version, add the `import` root and the scope to it by
hand (it is never overwritten).

## If the UGOS app can't do something

Everything above is a plain compose file, so you can run it over SSH instead:

```
docker compose -f /path/to/compose.yaml up -d
```

Put your edited copy on the NAS first. Use `docker compose -f /path/to/compose.yaml pull`
followed by `up -d` to update, and `docker compose -f /path/to/compose.yaml exec worker ionice -c3 nice -n 10 haversack scan`
to run commands in the container.

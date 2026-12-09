# deploy/burst-ca

Put the worker's **public** certificate here as `worker-cert.pem` (copied from the snapshot build server, see
`docs/runbooks/BURST_WORKER.md`). Compose mounts that one file, read-only, at `/etc/metis/burst/worker-cert.pem` (the folder itself is not mounted, and `up` fails if the file is missing), and the API host trusts only
this certificate for the worker (`METIS_BURST_CA_FILE=/etc/metis/burst/worker-cert.pem`).

The app checks the file at startup and refuses to start if it holds a private key or anything but PEM certificates. Never put `worker-key.pem` here, in the repository, or in `deploy/.env`. The folder's contents are git-ignored.

A single-file mount follows the file, not its name: after replacing `worker-cert.pem` (a new snapshot, a new certificate) run `docker compose up -d --force-recreate app` so the container sees the new file.

# deploy/registry

Put `manifest.json` of the published models here (the file `admet/registry/publish.py` writes; copy it from the model host). Compose
mounts this folder read-only at `/etc/metis/registry` and sets `METIS_REGISTRY_DIR` to it. The API host reads model cards, time
estimates and the expected model version from it, and refuses any worker answer whose version differs (`model_mismatch`). It holds
no weights: predictions run on the worker, whose snapshot must carry the same manifest.

With `METIS_BURST_MODE=hetzner` the API refuses to start unless this manifest exists and lists at least one model. The folder's
contents are git-ignored.

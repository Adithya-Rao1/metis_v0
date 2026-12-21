# ADMET code lives in a separate repo

`admet/` is a git submodule of the private `admet-uncertainty` repo; the tests that need Metis's backend stay in `tests/admet`.

```
git clone --recurse-submodules <metis-url>
```

```
git submodule update --init
```

Deploy checkouts, CI and Docker builds must fetch the submodule, which needs read access to the private repo.

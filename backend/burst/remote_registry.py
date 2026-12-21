"""A ModelRegistry whose `predict` runs on the worker. Cards, the model list and time estimates still come from the local
manifest (they need no weights), so the API host serves /models without the worker being up."""

from __future__ import annotations

from backend.schemas.interfaces import ModelCard, PredictionDetail

from .client import BurstClient
from .launcher import BurstError, Launcher


class RemoteModelRegistry:
    def __init__(self, local, client: BurstClient, launcher: Launcher) -> None:
        self._local, self._client, self._launcher = local, client, launcher

    def list_models(self) -> list[ModelCard]:
        return self._local.list_models()

    def model_card(self, endpoint: str) -> ModelCard:
        return self._local.model_card(endpoint)

    def time_estimate_seconds(self, endpoint: str, ensemble_n: int, n_compounds: int) -> float:
        return self._local.time_estimate_seconds(endpoint, ensemble_n, n_compounds)

    def predict(self, endpoint: str, canonical_smiles: str, ensemble_n: int) -> PredictionDetail:
        from admet.registry.registry import NotTrained, model_version_id

        # The worker's models must be the ones this host publishes: stored predictions point at this host's model version.
        # Asked first, locally, so an endpoint this host does not publish never wakes the worker (NotTrained).
        card = self._local.model_card(endpoint)
        expected = model_version_id(endpoint, card.version, card.weights_sha256)
        try:
            with self._launcher.lease():
                try:
                    raw = self._client.predict(endpoint, canonical_smiles, ensemble_n)
                except BurstError as exc:
                    if exc.code not in ("unavailable", "timeout"):
                        raise
                    raw = self._client.predict(
                        endpoint, canonical_smiles, ensemble_n
                    )  # inference is idempotent: retry once
        except BurstError as exc:
            if exc.code == "not_trained":
                raise NotTrained(endpoint) from None
            raise
        detail = PredictionDetail.model_validate(raw)
        p = detail.prediction
        if p.endpoint != endpoint or p.ensemble_n != ensemble_n or p.model_version_id != expected:
            # fixed code, no ids or values: the snapshot's models differ from this host's manifest (rebuild or republish)
            raise BurstError(
                "model_mismatch",
                "the worker answered with a different model version than this host publishes",
            )
        return detail

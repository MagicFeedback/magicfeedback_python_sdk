import hashlib
import json
import os
from urllib.parse import quote

import requests

from magicfeedback_sdk.utils.request import make_request

# Hard cap on how many files a single feedback may hold. Kept as a module
# constant so callers can reference it (and override per-call via
# `upload_attachment(..., max_attachments=...)`).
MAX_ATTACHMENTS = 3

# Feedback fields whose entries are {"key": ..., "value": ...} pairs. The API
# is inconsistent about `value`'s shape: the backend tables it maps to
# (FeedbackMetrics.values / FeedbackMetadata.values) are `array<string>`, but
# the inline JSON the API actually reads and writes stores whatever shape was
# last sent, so the same feedback can have `{"key": "channel", "value":
# "voice"}` next to `{"key": "agent", "value": ["sln"]}`. The SDK normalizes
# every bare scalar to a single-item list, both on the way out (create/update)
# and on the way in (get/get_id), so callers only ever see/send lists.
# `questions` is excluded: it is a distinct object shape (title/ref/position/
# ...), not a pair.
PAIR_VALUE_FIELDS = ("answers", "metadata", "metrics", "profile")


def _normalize_pair_values(feedback):
    """Wrap any bare scalar `value` in PAIR_VALUE_FIELDS entries into a list, in place."""
    for field in PAIR_VALUE_FIELDS:
        pairs = feedback.get(field)
        if not isinstance(pairs, list):
            continue
        for pair in pairs:
            if isinstance(pair, dict) and "value" in pair and not isinstance(pair["value"], list):
                pair["value"] = [pair["value"]]


def _normalize_metadata_item(item):
    """Normalize one ``update_metadata_batch`` entry to the API's shape.

    The batch endpoint expects ``{"feedbackId": str, "metadata": [{"name",
    "values"}]}``. For convenience each metadata entry may instead use the
    SDK-native ``{"key", "value"}`` pair shape, and a bare scalar ``values``/
    ``value`` is wrapped into a single-item list (mirroring
    ``_normalize_pair_values``). Names are trimmed but NOT lowercased, so this
    stays behaviorally identical to the single ``PUT /feedback/{id}/metadata``
    endpoint it batches. Raises ``ValueError`` if ``feedbackId`` is missing.
    """
    feedback_id = item.get("feedbackId") or item.get("feedback_id")
    if not feedback_id:
        raise ValueError("Each metadata batch item requires a 'feedbackId'")

    normalized = []
    for entry in item.get("metadata") or []:
        name = entry.get("name", entry.get("key"))
        if isinstance(name, str):
            name = name.strip()
        values = entry.get("values", entry.get("value"))
        if not isinstance(values, list):
            values = [] if values in (None, "") else [values]
        normalized.append({"name": name, "values": values})

    return {"feedbackId": feedback_id, "metadata": normalized}


class FeedbackAPI:
    def __init__(self, base_url, headers, logger, transport=None):
        self.base_url = base_url
        self.headers = headers
        self.logger = logger
        # The client's HttpTransport: shared connections + its timeout (None: one
        # connection per call, as before 1.0.27).
        self.transport = transport
        # integrationId -> {"companyId", "productId"}, read once per client.
        self._integrations = {}

    def create(self, feedback):
        """Create a feedback via ``POST /feedbacks``.

        ``name``, ``type``, ``identity`` and ``integrationId`` are required:
        ``ValueError`` is raised before anything is sent if one is missing.

        ``companyId`` and ``productId`` are optional. When either is missing or
        empty (``None`` or ``""``), it is copied from the integration, which the
        SDK reads once per ``integrationId`` (``GET /integrations/{id}``) and
        keeps for the life of the client (an integration without a company or
        product is read again on each call). The API can fill them from the
        integration too, but when the caller can't read it, it falls back to
        the caller's own company and no product; reading the integration here
        makes that case raise instead. Non-empty values the caller passed are
        never overwritten, and the copied values go into the request only, not
        into the caller's dict, so the dict can be reused for another
        integration. ``ValueError`` is raised if the integration has no
        company, or has no product and none was passed, or belongs to another
        company than the ``companyId`` passed, and ``requests.HTTPError`` if
        the API refuses the read (e.g. HTTP 406); nothing is created in either
        case. Passing both fields skips the lookup.
        """
        url = f"{self.base_url}/feedbacks"
        required_fields = ["name", "type", "identity", "integrationId"]
        for field in required_fields:
            if field not in feedback:
                raise ValueError(f"Missing required field: {field}")

        missing = [field for field in ("companyId", "productId") if not feedback.get(field)]
        if missing:
            integration_id = feedback["integrationId"]
            if not integration_id:
                raise ValueError("Missing required field: integrationId")
            if not isinstance(integration_id, str):
                raise ValueError("integrationId must be a string")
            integration = self._get_integration(integration_id)
            # Fill a shallow copy: ids written into the caller's dict would be
            # sent again if the caller reused it for another integration. The
            # nested lists stay shared, so the value wrapping below still
            # updates the caller's answers/metadata/metrics in place.
            feedback = dict(feedback)
            # Never pair a company with another company's product, as the API's
            # own fill doesn't either.
            company_id = feedback.get("companyId")
            if company_id and integration.get("companyId") and company_id != integration["companyId"]:
                raise ValueError(
                    f"Integration {integration_id} belongs to company "
                    f"{integration['companyId']}, not {company_id}"
                )
            for field in missing:
                if not integration.get(field):
                    raise ValueError(
                        f"Missing required field: {field} "
                        f"(integration {integration_id} has none; pass it explicitly)"
                    )
                if field == "productId" and not integration.get("companyId"):
                    raise ValueError(
                        f"Missing required field: productId "
                        f"(integration {integration_id} has no company; pass it explicitly)"
                    )
                feedback[field] = integration[field]

        _normalize_pair_values(feedback)

        return make_request("POST", url, self.headers, json=feedback, logger=self.logger, transport=self.transport)

    def _get_integration(self, integration_id):
        """Return the integration's companyId/productId, read once per client.

        Only complete answers are cached, so an integration that gets its
        product later is read again instead of failing for the life of the
        client.
        """
        if integration_id in self._integrations:
            return self._integrations[integration_id]
        url = f"{self.base_url}/integrations/{quote(integration_id, safe='')}"
        data = make_request("GET", url, self.headers, logger=self.logger, transport=self.transport) or {}
        if not isinstance(data, dict):
            raise ValueError(f"Unexpected response reading integration {integration_id!r}")
        ids = {field: data.get(field) for field in ("companyId", "productId")}
        if all(ids.values()):
            self._integrations[integration_id] = ids
        return ids

    def get_id(self, feedback_id, filter=None):
        url = f"{self.base_url}/feedbacks/{feedback_id}"
        if filter:
            url += f"?filter={json.dumps(filter)}"
        feedback = make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)
        if isinstance(feedback, dict):
            _normalize_pair_values(feedback)
        return feedback

    def get(self, filter=None):
        url = f"{self.base_url}/feedbacks"
        if filter:
            url += f"?filter={json.dumps(filter)}"
        feedbacks = make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)
        if isinstance(feedbacks, list):
            for feedback in feedbacks:
                if isinstance(feedback, dict):
                    _normalize_pair_values(feedback)
        return feedbacks

    def update(self, feedback_id, feedback):
        url = f"{self.base_url}/feedbacks/{feedback_id}"
        _normalize_pair_values(feedback)
        return make_request("PATCH", url, self.headers, json=feedback, logger=self.logger, transport=self.transport)

    def update_metadata_batch(self, items, mode=None):
        """Merge metadata into many feedbacks and trigger re-analysis.

        Additive (upsert by key): for each feedback the keys you send are added,
        or their values overwritten if the key already exists; every other
        existing key is KEPT. Nothing is ever deleted — omitting a key leaves it
        untouched, and an item with no metadata is a no-op. With
        ``mode="append"`` the values you send are added to the ones the key
        already holds instead of overwriting them, skipping any it holds
        already: use it for an event-log key such as ``deepdots_message``,
        which the default would wipe. The feedback is patched and re-queued
        (one full analysis run per feedback), and the analysis pipeline
        regenerates it — propagating the change to BigQuery ``insight.metadata``
        and the ``feedbackmetadata`` table. This targets the feedback's inline
        metadata (the store re-analysis republishes), not the normalized
        metadata table.

        The feedback ids are checked first, all or nothing: if any of them does
        not exist, is deprecated or belongs to a company you cannot see, the API
        answers 404 naming them, nothing is written, and this raises
        ``requests.HTTPError``. Only a failure writing or re-queuing one
        feedback is reported in ``failed`` without stopping the rest.

        :param items: list of ``{"feedbackId": str, "metadata": [{"name",
            "values"}]}``. Each metadata entry may use the SDK-native
            ``{"key", "value"}`` shape instead, and a bare scalar value is
            wrapped into a single-item list.
        :param mode: ``"merge"`` (what the API does when omitted) or
            ``"append"``.
        :returns: the API summary, e.g.
            ``{"feedbacks": N, "triggered": M, "failed": [...]}``.
        """
        if mode not in (None, "merge", "append"):
            raise ValueError("mode must be 'merge' or 'append'")
        url = f"{self.base_url}/feedbacks/metadata/batch"
        payload = {
            "items": [_normalize_metadata_item(item) for item in (items or [])]
        }
        if mode is not None:
            payload["mode"] = mode
        return make_request("POST", url, self.headers, json=payload, logger=self.logger, transport=self.transport)

    def delete(self, feedback_id):
        url = f"{self.base_url}/feedbacks/{feedback_id}"
        return make_request("DELETE", url, self.headers, logger=self.logger, transport=self.transport)

    def upload_attachment(
        self,
        feedback_id,
        file_path,
        filename=None,
        extra_data=None,
        max_attachments=MAX_ATTACHMENTS,
        check_duplicate_content=True,
    ):
        """Upload a file and attach it to a feedback.

        Before uploading, the feedback's existing attachments are fetched to
        enforce two guards (nothing is uploaded when a guard trips):

        * **At most ``max_attachments`` files** (default 3) per feedback. If the
          feedback already holds that many, ``ValueError`` is raised.
        * **No duplicate content.** The new file's bytes are SHA-256 hashed and
          compared against every existing attachment by *content*, not filename,
          so an identical file already attached under a different name is caught.
          On a match ``ValueError`` is raised. Set ``check_duplicate_content=
          False`` to skip this — it downloads each existing attachment to hash
          its bytes, which can be slow (and silently no-ops for attachments the
          SDK cannot download, e.g. a private bucket returning 403).

        The cap is a hard limit, so it fails **closed**: if the feedback's
        current attachments cannot be fetched, the upload is refused (rather than
        risk exceeding the cap). The per-file content download used for the
        duplicate check stays best-effort.

        :param max_attachments: cap on total attachments for the feedback.
        :param check_duplicate_content: when True (default), reject a file whose
            bytes are identical to one already attached.
        """
        # Read the new file once; the same bytes are hashed for the duplicate
        # check and streamed in the multipart upload (no double read).
        with open(file_path, "rb") as f:
            file_bytes = f.read()

        display_name = filename or os.path.basename(file_path)

        # --- Guards over the feedback's current attachments ------------------
        # Fail CLOSED on the cap: if we cannot determine the current count we
        # refuse rather than risk exceeding max_attachments. (Only the per-file
        # content download below — _attachment_content_hash — is best-effort.)
        try:
            existing = self._get_existing_attachments(feedback_id)
        except Exception as exc:
            raise ValueError(
                f"Could not verify existing attachments for feedback {feedback_id} "
                f"({exc}); refusing to upload '{display_name}' to avoid exceeding "
                f"the maximum of {max_attachments} attachment(s)."
            ) from exc

        # 1) Cap the number of files. `>=` because adding one more would exceed
        #    the cap (e.g. 3 existing + this one = 4 > 3).
        if len(existing) >= max_attachments:
            raise ValueError(
                f"Feedback {feedback_id} already has {len(existing)} attachment(s); "
                f"the maximum is {max_attachments}. '{display_name}' was not uploaded."
            )

        # 2) Reject content byte-for-byte identical to an existing attachment.
        if check_duplicate_content and existing:
            new_hash = hashlib.sha256(file_bytes).hexdigest()
            for att in existing:
                if self._attachment_content_hash(att) == new_hash:
                    raise ValueError(
                        f"Duplicate content: '{display_name}' is byte-for-byte "
                        f"identical to already-attached file "
                        f"'{att.get('filename') or att.get('id')}'. Nothing was uploaded."
                    )

        # --- Upload ----------------------------------------------------------
        url = f"{self.base_url}/feedbacks/{feedback_id}/attachments"
        files = {"file": (display_name, file_bytes)}
        data = {"filename": display_name}
        if extra_data is not None:
            data["extraData"] = json.dumps(extra_data) if not isinstance(extra_data, str) else extra_data

        # Remove Content-Type so requests sets it automatically with the multipart boundary
        headers = {k: v for k, v in self.headers.items() if k.lower() != "content-type"}

        return make_request("POST", url, headers, files=files, data=data, logger=self.logger, transport=self.transport)

    def _get_existing_attachments(self, feedback_id):
        """Return the feedback's current attachments (list of dicts).

        Propagates on a fetch failure (network / feedback not found) so the
        caller can fail closed on the hard max-files cap instead of silently
        allowing an upload that might exceed it.
        """
        feedback = self.get_id(
            feedback_id,
            filter={"include": [{"relation": "feedbackAttachments"}]},
        )
        attachments = (feedback or {}).get("feedbackAttachments") or []
        return attachments if isinstance(attachments, list) else []

    def _attachment_content_hash(self, attachment):
        """SHA-256 hex of an existing attachment's content, or ``None``.

        The server stores a URL, not a content hash, so the file is downloaded
        to hash it. Best-effort: any failure (no URL, 403 on a private bucket,
        network error) returns ``None``, so that attachment is simply ignored in
        the duplicate check instead of blocking the upload.
        """
        url = attachment.get("url")
        if not url:
            return None
        try:
            if self.transport is not None:
                resp = self.transport.request("GET", url, timeout=30)
            else:
                resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            return hashlib.sha256(resp.content).hexdigest()
        except Exception as exc:
            if self.logger:
                self.logger.warning(
                    "Could not download existing attachment %s to check for "
                    "duplicate content (%s); ignoring it in the check.",
                    attachment.get("id") or url, exc,
                )
            return None

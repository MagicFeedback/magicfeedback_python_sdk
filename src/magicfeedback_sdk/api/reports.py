# reports.py
from typing import Any, Dict, Optional
import json

from magicfeedback_sdk.utils.request import make_request


class ReportsAPI:
    """
    Lightweight client for reporting-related endpoints.

    Currently supports:
      - GET /reporting/report/newsletter?filter=<LoopBackFilterJSON>
    """

    def __init__(self, base_url: str, headers: Dict[str, str], logger: Any = None, transport=None):
        self.base_url = base_url.rstrip("/")
        self.headers = headers
        self.logger = logger
        # The client's HttpTransport: shared connections + its timeout (None: one
        # connection per call, as before 1.0.27).
        self.transport = transport

    def get(self, filter=None):
        url = f"{self.base_url}/reporting/report"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)

    def get_newsletter(self, filter=None):
        url = f"{self.base_url}/reporting/report/newsletter"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)
    
    def update(self, report_id, report):
        url = f"{self.base_url}/reporting/report/{report_id}"
        return make_request("PATCH", url, self.headers, json=report, logger=self.logger, transport=self.transport)

    def regenerate(self, report_id, body=None):
        """
        Regenerate/republish a report.

        Args:
            report_id: Report UUID to regenerate
            body: Optional request body for publish configuration

        Returns:
            Response from the publish endpoint
        """
        url = f"{self.base_url}/reporting/report/{report_id}/publish"
        return make_request("POST", url, self.headers, json=body or {}, logger=self.logger, transport=self.transport)
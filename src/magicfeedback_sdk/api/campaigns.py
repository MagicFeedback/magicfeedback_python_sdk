from magicfeedback_sdk.utils.request import make_request


class CampaignsAPI:
    def __init__(self, base_url, headers, logger, transport=None):
        self.base_url = base_url
        self.headers = headers
        self.logger = logger
        # The client's HttpTransport: shared connections + its timeout (None: one
        # connection per call, as before 1.0.27).
        self.transport = transport

    def create(self, campaign):
        url = f"{self.base_url}/campaigns"
        required_fields = ["name", "companyId"]
        for field in required_fields:
            if field not in campaign:
                raise ValueError(f"Missing required field: {field}")
        return make_request("POST", url, self.headers, json=campaign, logger=self.logger, transport=self.transport)

    def get(self, filter=None):
        url = f"{self.base_url}/campaigns"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)

    def create_session(self, campaign_id, session):
        url = f"{self.base_url}/campaigns/{campaign_id}/session"
        required_fields = ["crmContactId"]
        for field in required_fields:
            if field not in session:
                raise ValueError(f"Missing required field: {field}")
        if not session.get("crmContactId"):
            raise ValueError("Contact ID cannot be empty.")
        return make_request("POST", url, self.headers, json=session, logger=self.logger, transport=self.transport)

    def get_sessions(self, campaign_id, filter=None):
        url = f"{self.base_url}/campaigns/{campaign_id}/session"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)
    
    def get_sessions_feedbacks(self, campaign_id, filter=None):
        url = f"{self.base_url}/campaigns/{campaign_id}/sessions/feedback"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)

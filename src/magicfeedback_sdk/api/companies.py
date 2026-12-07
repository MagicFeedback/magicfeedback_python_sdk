from magicfeedback_sdk.utils.request import make_request


class CompaniesAPI:
    def __init__(self, base_url, headers, logger, transport=None):
        self.base_url = base_url
        self.headers = headers
        self.logger = logger
        # The client's HttpTransport: shared connections + its timeout (None: one
        # connection per call, as before 1.0.27).
        self.transport = transport

    def get(self, filter=None):
        url = f"{self.base_url}/companies"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)
    
    def get_id(self, id, filter=None):
        url = f"{self.base_url}/companies/{id}"
        if filter:
            import json
            url += f"?filter={json.dumps(filter)}"
        return make_request("GET", url, self.headers, logger=self.logger, transport=self.transport)
